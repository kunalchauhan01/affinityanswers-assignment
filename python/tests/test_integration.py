#!/usr/bin/env python3
"""End-to-end test of the scrape/paginate/write pipeline against a local server.

The parser tests cover the HTML; this one covers everything around it —
building the request, following pagination, de-duplicating, and writing CSV —
without ever touching the real MDComputers site.

Run with pytest:      pytest -q
Run without pytest:   python tests/test_integration.py
"""

from __future__ import annotations

import csv
import http.server
import socketserver
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import scrape_mdcomputers as md  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
REQUEST_LOG: list[dict] = []


class FixtureHandler(http.server.BaseHTTPRequestHandler):
    """Serves page 1 and page 2 of a fake search result set."""

    def do_GET(self):  # noqa: N802 - name fixed by BaseHTTPRequestHandler
        parsed = urlparse(self.path)

        if parsed.path.endswith("robots.txt"):
            self._respond(b"User-agent: *\nAllow: /\n", "text/plain")
            return

        query = parse_qs(parsed.query)
        REQUEST_LOG.append(query)  # only search requests are asserted on

        page = int(query.get("page", ["1"])[0])
        if page == 1:
            body = (FIXTURES / "journal_theme.html").read_bytes()
        elif page == 2:
            # Deliberately a different theme, to prove selector fallback works
            # even when the markup changes between pages.
            body = (FIXTURES / "opencart_default.html").read_bytes()
        else:
            body = b"<html><body>There is no product that matches.</body></html>"

        self._respond(body, "text/html; charset=utf-8")

    def _respond(self, body: bytes, content_type: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # silence the default stderr spam
        pass


def _serve():
    """Start the fixture server, return (url, shutdown_callable)."""
    httpd = socketserver.TCPServer(("127.0.0.1", 0), FixtureHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return f"http://127.0.0.1:{port}/index.php", httpd.shutdown


def test_scrape_follows_pagination_and_writes_csv():
    url, shutdown = _serve()
    original_endpoint, original_robots = md.SEARCH_ENDPOINT, md.ROBOTS_URL
    REQUEST_LOG.clear()

    try:
        md.SEARCH_ENDPOINT = url
        md.ROBOTS_URL = url.replace("/index.php", "/robots.txt")

        products = md.scrape(
            search_term="external harddrive",
            limit=100,
            delay=0,          # no politeness pause against our own server
            timeout=5,
            retries=0,
        )

        # Page 1 says "(2 Pages)", so exactly two requests should have gone out.
        assert len(REQUEST_LOG) == 2, REQUEST_LOG
        assert REQUEST_LOG[0]["search"] == ["external harddrive"]
        assert REQUEST_LOG[0]["route"] == ["product/search"]
        assert REQUEST_LOG[0]["limit"] == ["100"]
        assert REQUEST_LOG[1]["page"] == ["2"]

        # 2 products per page, none shared between them.
        assert len(products) == 4
        assert {p.page for p in products} == {1, 2}
        assert len({p.product_url for p in products}) == 4

        by_name = {p.name: p for p in products}
        assert by_name["WD My Passport 4TB USB 3.2 Gen 1 Portable Hard Drive"].price == 9300.0
        assert by_name["Seagate Expansion 1TB Portable External Hard Drive"].price == 4150.0

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.csv"
            md.write_csv(products, out)
            with out.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))

            assert len(rows) == 4
            assert list(rows[0].keys()) == md.FIELDNAMES
            assert rows[0]["search_term"] == "external harddrive"
            assert rows[0]["currency"] == "INR"

            out_json = Path(tmp) / "out.json"
            md.write_json(products, out_json)
            assert out_json.read_text(encoding="utf-8").lstrip().startswith("[")
    finally:
        md.SEARCH_ENDPOINT, md.ROBOTS_URL = original_endpoint, original_robots
        shutdown()


def test_scrape_stops_on_a_page_with_no_products():
    url, shutdown = _serve()
    original_endpoint, original_robots = md.SEARCH_ENDPOINT, md.ROBOTS_URL
    REQUEST_LOG.clear()

    try:
        md.SEARCH_ENDPOINT = url
        md.ROBOTS_URL = url.replace("/index.php", "/robots.txt")
        # max_pages=1 must be honoured even though the page advertises 2 pages.
        products = md.scrape("external harddrive", max_pages=1, delay=0, timeout=5, retries=0)
        assert len(REQUEST_LOG) == 1
        assert len(products) == 2
    finally:
        md.SEARCH_ENDPOINT, md.ROBOTS_URL = original_endpoint, original_robots
        shutdown()


def _run_standalone() -> int:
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
