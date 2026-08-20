#!/usr/bin/env python3
"""Scrape product details from MDComputers for a given search term.

Target: https://mdcomputers.in/?route=product/search&search=<term>

MDComputers runs on OpenCart with a customised (Journal-style) theme, so the
markup is not guaranteed to be stable. Rather than hard-coding one CSS path,
every field is resolved through an ordered list of candidate selectors and the
product container itself is chosen by whichever strategy yields the most
matches. That keeps the scraper working across the stock OpenCart theme, the
Journal theme, and minor front-end tweaks.

Usage
-----
    python scrape_mdcomputers.py "external harddrive"
    python scrape_mdcomputers.py "ssd 1tb" --max-pages 3 --format both
    python scrape_mdcomputers.py "rtx 4070" --limit 100 --delay 1.5 -o gpus.csv

Author: written as a take-home exercise for the AffinityAnswers internship.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import random
import re
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import parse_qs, urljoin, urlparse
from urllib.robotparser import RobotFileParser

try:
    import requests
    from bs4 import BeautifulSoup
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry
except ImportError as exc:  # pragma: no cover - dependency guard
    sys.exit(
        f"Missing dependency: {exc.name}. Install them with:\n"
        "    pip install -r requirements.txt"
    )

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

SITE_ROOT = "https://mdcomputers.in/"
SEARCH_ENDPOINT = "https://mdcomputers.in/index.php"
ROBOTS_URL = urljoin(SITE_ROOT, "/robots.txt")

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# Ordered by specificity. The strategy that finds the most containers wins.
CONTAINER_SELECTORS = [
    "div.product-grid-item",
    "div.product-layout div.product-thumb",
    "div.product-layout",
    "div.product-thumb",
    "div.product-grid div.product-item",
    "[itemtype*='schema.org/Product']",
    "li.product",
]

NAME_SELECTORS = [
    "h3.product-entities-title a",
    ".product-entities-title a",
    "div.name a",
    ".caption .name a",
    ".caption h4 a",
    "h4 a",
    ".product-name a",
    "a.product-title",
    "[itemprop='name']",
]

PRICE_NEW_SELECTORS = [".price-new", "span.price-new", ".price .price-new", "[itemprop='price']"]
PRICE_OLD_SELECTORS = [".price-old", "span.price-old", ".price .price-old", "del"]
PRICE_BLOCK_SELECTORS = [".price", ".product-price", "[itemprop='offers']"]

AVAILABILITY_SELECTORS = [
    ".stat-1 .stat-1-value",
    ".stat-2 .stat-2-value",
    ".stat-1",
    ".stat-2",
    ".availability",
    ".stock",
    "[itemprop='availability']",
]

BRAND_SELECTORS = [".stat-2 .stat-2-value", ".brand", "[itemprop='brand']"]
IMAGE_SELECTORS = ["div.image img", ".image img", "img.img-responsive", "img"]

AVAILABILITY_RE = re.compile(
    r"(in\s*stock|out\s*of\s*stock|sold\s*out|pre[\s\-]*order|"
    r"call\s*for\s*price|\d+\s*[-–]\s*\d+\s*(?:business\s*)?days?)",
    re.IGNORECASE,
)
RESULTS_RE = re.compile(
    r"Showing\s+\d+\s+to\s+\d+\s+of\s+(\d+)\s*\((\d+)\s+Pages?\)", re.IGNORECASE
)
MONEY_RE = re.compile(r"(-?[\d][\d,\s]*\.?\d*)")
LABEL_RE = re.compile(r"^\s*(availability|brand|stock|status)\s*:\s*", re.IGNORECASE)

LOG = logging.getLogger("mdcomputers")


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #


@dataclass
class Product:
    """One product tile from a search results page."""

    name: str
    price: Optional[float] = None
    price_old: Optional[float] = None
    discount_pct: Optional[float] = None
    currency: str = "INR"
    availability: Optional[str] = None
    brand: Optional[str] = None
    product_id: Optional[str] = None
    product_url: Optional[str] = None
    image_url: Optional[str] = None
    page: Optional[int] = None
    search_term: Optional[str] = None

    def finalise(self) -> "Product":
        """Fill in derived fields once the raw ones are populated."""
        if self.price is not None and self.price_old and self.price_old > self.price:
            self.discount_pct = round((self.price_old - self.price) / self.price_old * 100, 2)
        return self


FIELDNAMES = list(Product.__dataclass_fields__.keys())  # stable CSV column order


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def clean(text: Optional[str]) -> Optional[str]:
    """Collapse whitespace and strip; return None for empty strings."""
    if text is None:
        return None
    collapsed = re.sub(r"\s+", " ", text).strip()
    return collapsed or None


def parse_money(text: Optional[str]) -> Optional[float]:
    """Turn '₹1,299.00' / 'Rs. 550' / '1 299' into a float."""
    if not text:
        return None
    # Drop the tax line OpenCart appends inside the price block.
    text = re.split(r"ex\s*tax", text, flags=re.IGNORECASE)[0]
    match = MONEY_RE.search(text)
    if not match:
        return None
    try:
        return float(match.group(1).replace(",", "").replace(" ", ""))
    except ValueError:
        return None


def first_text(node, selectors: Iterable[str]) -> Optional[str]:
    """Return the text of the first selector that matches and is non-empty."""
    for selector in selectors:
        found = node.select_one(selector)
        if found:
            value = clean(found.get_text(" ", strip=True))
            if value:
                return value
    return None


def strip_label(text: Optional[str]) -> Optional[str]:
    """'Availability: In Stock' -> 'In Stock'."""
    if not text:
        return None
    return clean(LABEL_RE.sub("", text))


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "results"


# --------------------------------------------------------------------------- #
# HTTP layer
# --------------------------------------------------------------------------- #


def build_session(user_agent: str, retries: int) -> requests.Session:
    """A session with browser-ish headers and automatic retry/backoff."""
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-IN,en;q=0.9",
            "Connection": "keep-alive",
            "Upgrade-Insecure-Requests": "1",
        }
    )
    retry = Retry(
        total=retries,
        connect=retries,
        read=retries,
        status=retries,
        backoff_factor=1.0,
        status_forcelist=(408, 429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET"]),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=4)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def robots_allows(url: str, user_agent: str) -> Optional[bool]:
    """Check robots.txt. Returns None when robots.txt cannot be read."""
    parser = RobotFileParser()
    parser.set_url(ROBOTS_URL)
    try:
        parser.read()
    except Exception as exc:  # network problems shouldn't be fatal
        LOG.debug("Could not read robots.txt: %s", exc)
        return None
    return parser.can_fetch(user_agent, url)


def fetch_page(
    session: requests.Session,
    search_term: str,
    page: int,
    limit: int,
    timeout: float,
    dump_dir: Optional[Path] = None,
) -> Optional[str]:
    """Fetch one page of search results and return the HTML."""
    params = {
        "route": "product/search",
        "search": search_term,
        "limit": limit,
        "page": page,
    }
    try:
        response = session.get(SEARCH_ENDPOINT, params=params, timeout=timeout)
    except requests.RequestException as exc:
        LOG.error("Request failed for page %d: %s", page, exc)
        return None

    LOG.info("GET %s -> %s", response.url, response.status_code)
    if response.status_code != 200:
        LOG.error("Page %d returned HTTP %d, skipping", page, response.status_code)
        return None

    if dump_dir:
        dump_dir.mkdir(parents=True, exist_ok=True)
        target = dump_dir / f"page-{page}.html"
        target.write_text(response.text, encoding="utf-8")
        LOG.info("Saved raw HTML to %s", target)

    return response.text


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #


def pick_containers(soup: BeautifulSoup) -> tuple[list, str]:
    """Choose the selector that finds the most product tiles."""
    best: list = []
    best_selector = ""
    for selector in CONTAINER_SELECTORS:
        found = soup.select(selector)
        if len(found) > len(best):
            best, best_selector = found, selector
    return best, best_selector


def extract_availability(container) -> Optional[str]:
    """Pull stock status out of the tile, label-stripped."""
    for selector in AVAILABILITY_SELECTORS:
        for node in container.select(selector):
            text = clean(node.get_text(" ", strip=True))
            if text and AVAILABILITY_RE.search(text):
                return strip_label(text)
    # Last resort: scan the whole tile for a stock-like phrase.
    match = AVAILABILITY_RE.search(container.get_text(" ", strip=True))
    return clean(match.group(0)) if match else None


def extract_product_id(container, product_url: Optional[str]) -> Optional[str]:
    """OpenCart exposes the product id in the cart button or the URL."""
    node = container.select_one("[data-product-id]")
    if node and node.get("data-product-id"):
        return str(node["data-product-id"])

    for button in container.select("button[onclick], a[onclick]"):
        match = re.search(r"cart\.add\(\s*['\"]?(\d+)", button.get("onclick", ""))
        if match:
            return match.group(1)

    if product_url:
        query = parse_qs(urlparse(product_url).query)
        if "product_id" in query:
            return query["product_id"][0]
    return None


def extract_image(container, base_url: str) -> Optional[str]:
    """Prefer data-src because the theme lazy-loads thumbnails."""
    for selector in IMAGE_SELECTORS:
        img = container.select_one(selector)
        if not img:
            continue
        for attribute in ("data-src", "data-original", "data-lazy", "src"):
            value = img.get(attribute)
            if value and not value.startswith("data:"):
                return urljoin(base_url, value)
    return None


def extract_product(container, base_url: str, page: int, search_term: str) -> Optional[Product]:
    """Build a Product from one tile, or None if it isn't a real product."""
    name = first_text(container, NAME_SELECTORS)
    link_node = None
    for selector in NAME_SELECTORS:
        link_node = container.select_one(selector)
        if link_node is not None and link_node.get("href"):
            break

    if not name:
        # Some themes only put the title in the thumbnail's alt text.
        img = container.select_one("img[alt]")
        name = clean(img.get("alt")) if img else None
    if not name:
        return None

    href = link_node.get("href") if link_node is not None else None
    if not href:
        anchor = container.select_one("a[href]")
        href = anchor.get("href") if anchor else None
    product_url = urljoin(base_url, href) if href else None

    price = parse_money(first_text(container, PRICE_NEW_SELECTORS))
    price_old = parse_money(first_text(container, PRICE_OLD_SELECTORS))
    if price is None:
        # No sale price: the plain .price block holds the only figure.
        price = parse_money(first_text(container, PRICE_BLOCK_SELECTORS))

    brand = strip_label(first_text(container, BRAND_SELECTORS))
    if brand and AVAILABILITY_RE.search(brand):
        brand = None  # that selector matched the stock line instead

    product = Product(
        name=name,
        price=price,
        price_old=price_old,
        availability=extract_availability(container),
        brand=brand,
        product_id=extract_product_id(container, product_url),
        product_url=product_url,
        image_url=extract_image(container, base_url),
        page=page,
        search_term=search_term,
    )
    return product.finalise()


def parse_products(html: str, page: int, search_term: str, base_url: str = SITE_ROOT) -> list[Product]:
    """Parse every product tile on a search results page."""
    soup = BeautifulSoup(html, "lxml")
    containers, selector = pick_containers(soup)
    if not containers:
        LOG.warning("No product containers found on page %d", page)
        return []

    LOG.debug("Page %d: %d containers via '%s'", page, len(containers), selector)
    products = []
    for container in containers:
        product = extract_product(container, base_url, page, search_term)
        if product:
            products.append(product)
    return products


def detect_total_pages(html: str) -> Optional[int]:
    """Read 'Showing 1 to 20 of 45 (3 Pages)', falling back to pagination links."""
    soup = BeautifulSoup(html, "lxml")

    match = RESULTS_RE.search(soup.get_text(" ", strip=True))
    if match:
        return int(match.group(2))

    highest = 0
    for anchor in soup.select("ul.pagination a[href], .pagination a[href]"):
        query = parse_qs(urlparse(anchor["href"]).query)
        for value in query.get("page", []):
            if value.isdigit():
                highest = max(highest, int(value))
    return highest or None


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #


def scrape(
    search_term: str,
    max_pages: Optional[int] = None,
    limit: int = 100,
    delay: float = 1.0,
    timeout: float = 30.0,
    retries: int = 3,
    user_agent: str = DEFAULT_USER_AGENT,
    dump_dir: Optional[Path] = None,
    strict_robots: bool = False,
) -> list[Product]:
    """Walk the search result pages and collect de-duplicated products."""
    session = build_session(user_agent, retries)

    allowed = robots_allows(f"{SEARCH_ENDPOINT}?route=product/search", user_agent)
    if allowed is False:
        message = "robots.txt disallows the search endpoint for this user agent."
        if strict_robots:
            LOG.error("%s Aborting because --strict-robots is set.", message)
            return []
        LOG.warning("%s Continuing anyway (pass --strict-robots to abort).", message)

    products: list[Product] = []
    seen: set[str] = set()
    page = 1
    total_pages: Optional[int] = None

    while True:
        html = fetch_page(session, search_term, page, limit, timeout, dump_dir)
        if html is None:
            break

        if total_pages is None:
            total_pages = detect_total_pages(html)
            if total_pages:
                LOG.info("Detected %d result page(s)", total_pages)

        batch = parse_products(html, page, search_term)
        if not batch:
            LOG.info("Page %d had no products, stopping.", page)
            break

        fresh = 0
        for product in batch:
            key = product.product_url or f"{product.name}|{product.price}"
            if key in seen:
                continue
            seen.add(key)
            products.append(product)
            fresh += 1

        LOG.info("Page %d: %d products (%d new)", page, len(batch), fresh)
        if fresh == 0:
            LOG.info("Page %d was all duplicates, stopping.", page)
            break

        page += 1
        if max_pages and page > max_pages:
            break
        if total_pages and page > total_pages:
            break

        # Be polite: jittered pause between requests.
        time.sleep(delay + random.uniform(0, delay * 0.4))

    return products


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #


def write_csv(products: list[Product], path: Path) -> None:
    # utf-8-sig so the ₹-adjacent text and Excel get along.
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDNAMES)
        writer.writeheader()
        for product in products:
            writer.writerow(asdict(product))


def write_json(products: list[Product], path: Path) -> None:
    payload = [asdict(product) for product in products]
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def print_preview(products: list[Product], rows: int) -> None:
    if not products:
        return
    print(f"\n{'PRICE':>10}  {'MRP':>10}  {'STOCK':<14}  NAME")
    print("-" * 100)
    for product in products[:rows]:
        price = f"{product.price:,.0f}" if product.price is not None else "-"
        old = f"{product.price_old:,.0f}" if product.price_old is not None else "-"
        stock = (product.availability or "-")[:14]
        print(f"{price:>10}  {old:>10}  {stock:<14}  {product.name[:60]}")
    if len(products) > rows:
        print(f"... and {len(products) - rows} more")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scrape product details from MDComputers for a search term.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            '  %(prog)s "external harddrive"\n'
            '  %(prog)s "ssd 1tb" --max-pages 3 --format both\n'
            '  %(prog)s "rtx 4070" -o gpus.csv --delay 2 --verbose\n'
        ),
    )
    parser.add_argument("search", nargs="+", help="search term, e.g. \"external harddrive\"")
    parser.add_argument("-o", "--out", help="output path (extension set by --format)")
    parser.add_argument(
        "-f", "--format", choices=("csv", "json", "both"), default="csv",
        help="output format (default: csv)",
    )
    parser.add_argument("--max-pages", type=int, help="stop after N result pages")
    parser.add_argument(
        "--limit", type=int, default=100,
        help="products requested per page, OpenCart caps this (default: 100)",
    )
    parser.add_argument("--delay", type=float, default=1.0, help="seconds between requests (default: 1.0)")
    parser.add_argument("--timeout", type=float, default=30.0, help="per-request timeout (default: 30)")
    parser.add_argument("--retries", type=int, default=3, help="retry attempts per request (default: 3)")
    parser.add_argument("--user-agent", default=DEFAULT_USER_AGENT, help="override the User-Agent header")
    parser.add_argument("--dump-html", metavar="DIR", help="save each raw page for debugging")
    parser.add_argument("--strict-robots", action="store_true", help="abort if robots.txt disallows the path")
    parser.add_argument("--preview", type=int, default=10, help="rows to print to the console (default: 10)")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    parser.add_argument("-q", "--quiet", action="store_true", help="errors only")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)

    level = logging.INFO
    if args.verbose:
        level = logging.DEBUG
    elif args.quiet:
        level = logging.ERROR
    logging.basicConfig(level=level, format="%(levelname)-7s %(message)s", stream=sys.stderr)

    search_term = " ".join(args.search).strip()
    if not search_term:
        LOG.error("Empty search term.")
        return 2

    LOG.info("Searching MDComputers for %r", search_term)
    products = scrape(
        search_term=search_term,
        max_pages=args.max_pages,
        limit=args.limit,
        delay=args.delay,
        timeout=args.timeout,
        retries=args.retries,
        user_agent=args.user_agent,
        dump_dir=Path(args.dump_html) if args.dump_html else None,
        strict_robots=args.strict_robots,
    )

    if not products:
        LOG.error("No products scraped. Re-run with --dump-html debug/ to inspect the HTML.")
        return 1

    stem = Path(args.out).with_suffix("") if args.out else Path(f"mdcomputers_{slugify(search_term)}")
    written = []
    if args.format in ("csv", "both"):
        target = stem.with_suffix(".csv")
        write_csv(products, target)
        written.append(target)
    if args.format in ("json", "both"):
        target = stem.with_suffix(".json")
        write_json(products, target)
        written.append(target)

    print_preview(products, args.preview)
    print(f"\nScraped {len(products)} products -> {', '.join(str(p) for p in written)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
