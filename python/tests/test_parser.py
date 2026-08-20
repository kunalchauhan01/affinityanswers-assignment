#!/usr/bin/env python3
"""Parser tests for scrape_mdcomputers.py.

The HTTP layer is deliberately untested here; what actually breaks in a scraper
is the parsing, so these tests pin it against two saved snapshots of the markup
MDComputers/OpenCart can serve.

Run with pytest:      pytest -q
Run without pytest:   python tests/test_parser.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scrape_mdcomputers import (  # noqa: E402
    detect_total_pages,
    parse_money,
    parse_products,
    slugify,
    strip_label,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# Field-level helpers
# --------------------------------------------------------------------------- #


def test_parse_money_handles_indian_formatting():
    assert parse_money("₹5,499") == 5499.0
    assert parse_money("₹ 9,300") == 9300.0
    assert parse_money("Rs. 1,29,999.50") == 129999.50
    assert parse_money("₹5,499 Ex Tax: ₹4,660") == 5499.0
    assert parse_money("Call for price") is None
    assert parse_money("") is None
    assert parse_money(None) is None


def test_strip_label():
    assert strip_label("Availability: In Stock") == "In Stock"
    assert strip_label("Brand: Western Digital") == "Western Digital"
    assert strip_label("In Stock") == "In Stock"


def test_slugify():
    assert slugify("external harddrive") == "external-harddrive"
    assert slugify("RTX 4070 Ti / Super") == "rtx-4070-ti-super"


# --------------------------------------------------------------------------- #
# Stock OpenCart theme
# --------------------------------------------------------------------------- #


def test_opencart_default_theme():
    products = parse_products(load("opencart_default.html"), page=1, search_term="external harddrive")
    assert len(products) == 2

    first = products[0]
    assert first.name == "WD Elements 2TB USB 3.0 Portable External Hard Drive"
    assert first.price == 5499.0
    assert first.price_old == 7200.0
    assert first.discount_pct == 23.62  # derived, not scraped
    assert first.product_id == "12345"
    assert first.product_url.startswith("https://mdcomputers.in/index.php?route=product/product")
    assert first.image_url == "https://mdcomputers.in/image/cache/catalog/wd-elements-2tb-228x228.jpg"
    assert first.page == 1
    assert first.search_term == "external harddrive"

    second = products[1]
    # No sale price on this tile: the plain .price block is the only figure.
    assert second.price == 4150.0
    assert second.price_old is None
    assert second.discount_pct is None
    assert second.product_id == "67890"
    # Relative hrefs must be resolved against the site root.
    assert second.product_url.startswith("https://mdcomputers.in/")


def test_opencart_default_pagination():
    assert detect_total_pages(load("opencart_default.html")) == 3


# --------------------------------------------------------------------------- #
# Journal theme (what the live site actually uses)
# --------------------------------------------------------------------------- #


def test_journal_theme():
    products = parse_products(load("journal_theme.html"), page=1, search_term="external harddrive")
    assert len(products) == 2

    first = products[0]
    assert first.name == "WD My Passport 4TB USB 3.2 Gen 1 Portable Hard Drive"
    assert first.price == 9300.0
    assert first.price_old == 12250.0
    assert first.availability == "In Stock"
    assert first.brand == "Western Digital"
    assert first.product_id == "55501"  # read from data-product-id
    # The <img src> is a base64 placeholder; the real URL is in data-src.
    assert first.image_url.endswith("wd-my-passport-4tb-300x300.jpg")
    assert not first.image_url.startswith("data:")

    second = products[1]
    assert second.availability == "Out Of Stock"
    assert second.brand == "Seagate"
    assert second.price == 11999.0
    assert second.price_old is None


def test_journal_pagination():
    assert detect_total_pages(load("journal_theme.html")) == 2


# --------------------------------------------------------------------------- #
# Degenerate input
# --------------------------------------------------------------------------- #


def test_empty_page_returns_nothing():
    html = "<html><body><h1>There is no product that matches the search criteria.</h1></body></html>"
    assert parse_products(html, page=1, search_term="zzzz") == []
    assert detect_total_pages(html) is None


def _run_standalone() -> int:
    """Minimal runner so the suite works without pytest installed."""
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    failures = 0
    for test in tests:
        try:
            test()
        except AssertionError as exc:
            failures += 1
            print(f"FAIL  {test.__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"ERROR {test.__name__}: {type(exc).__name__}: {exc}")
        else:
            print(f"ok    {test.__name__}")
    print(f"\n{len(tests) - failures}/{len(tests)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run_standalone())
