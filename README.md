# AffinityAnswers — Full Stack Development Internship assignment

Two independent exercises:

| # | Task | Solution |
|---|------|----------|
| 1 | Scrape product details from MDComputers for a search term | [`python/scrape_mdcomputers.py`](python/scrape_mdcomputers.py) |
| 2 | Shell script: company name, location and founding year from the S&P 500 CSV, sorted by year | [`shell/sp500_companies.sh`](shell/sp500_companies.sh) |

Both come with test suites. `python/tests/` has 10 tests, `shell/tests/` has 11.

```
.
├── python/
│   ├── scrape_mdcomputers.py       # task 1
│   └── tests/
│       ├── fixtures/               # saved snapshots of both OpenCart themes
│       ├── test_parser.py          # HTML parsing
│       └── test_integration.py     # fetch → paginate → de-dup → CSV, via a local server
├── shell/
│   ├── sp500_companies.sh          # task 2
│   └── tests/
│       ├── fixture_tricky.csv      # every CSV quoting trap the real file has
│       └── run_tests.sh
├── samples/                        # committed example output
└── requirements.txt
```

---

## Task 1 — MDComputers scraper

Scrapes the search results at
`https://mdcomputers.in/?route=product/search&search=<term>`
and writes one row per product.

### Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

### Run

```bash
cd python
python scrape_mdcomputers.py "external harddrive"
python scrape_mdcomputers.py "ssd 1tb" --max-pages 3 --format both
python scrape_mdcomputers.py "rtx 4070" -o gpus.csv --delay 2 --verbose
```

Console preview plus a CSV/JSON file:

```
     PRICE         MRP  STOCK           NAME
----------------------------------------------------------------------------
     9,300      12,250  In Stock        WD My Passport 4TB USB 3.2 Gen 1 Por…
    11,999           -  Out Of Stock    Seagate One Touch 5TB External Hard …

Scraped 45 products -> mdcomputers_external-harddrive.csv
```

### Fields captured

`name`, `price`, `price_old`, `discount_pct`, `currency`, `availability`, `brand`,
`product_id`, `product_url`, `image_url`, `page`, `search_term`

`discount_pct` is derived from the two prices rather than read off the sale badge,
so it stays correct even when the badge is missing or rounded.

### Options

| Flag | Meaning |
|------|---------|
| `-o, --out` | output path (extension comes from `--format`) |
| `-f, --format` | `csv` (default), `json`, or `both` |
| `--max-pages N` | stop after N result pages |
| `--limit N` | products per page (default 100) |
| `--delay S` | pause between requests, jittered (default 1.0s) |
| `--timeout S` | per-request timeout (default 30s) |
| `--retries N` | retry attempts with exponential backoff (default 3) |
| `--user-agent` | override the UA string |
| `--dump-html DIR` | save each raw page — the first thing to reach for when the site's markup changes |
| `--strict-robots` | abort instead of warning if `robots.txt` disallows the path |
| `--preview N` | console rows to print |
| `-v` / `-q` | debug / errors-only logging |

### Design notes

**Selector fallbacks instead of one hard-coded path.** MDComputers runs OpenCart with
a customised (Journal-style) theme, so the markup is not a stable contract. Each field
resolves through an ordered list of candidate selectors, and the product container is
chosen by whichever strategy yields the most matches. The scraper handles the stock
OpenCart theme and the Journal theme with the same code path — `test_integration.py`
deliberately serves a *different theme on each page* to prove it.

**Pagination.** Reads the total from OpenCart's `Showing 1 to 20 of 45 (3 Pages)`
footer, falling back to the highest `page=` value in the pagination links. It also
stops early if a page returns nothing or returns only products already seen, so a
missing footer can't cause an infinite loop.

**Politeness and resilience.** A jittered delay between requests, a `urllib3` retry
policy with exponential backoff on 429/5xx, a browser-like `User-Agent`, and a
`robots.txt` check that warns by default and aborts under `--strict-robots`.

**Price parsing.** `₹1,29,999.50` → `129999.5`. The `Ex Tax:` suffix OpenCart appends
inside the price block is stripped before parsing, which is the usual way a naive
regex ends up recording the tax-exclusive figure as the price.

**Lazy-loaded images.** The theme puts a base64 placeholder in `src` and the real URL
in `data-src`, so `data-src`/`data-original`/`data-lazy` are preferred over `src`.

### Tests

```bash
cd python
python tests/test_parser.py        # or: pytest -q
python tests/test_integration.py
```

`test_integration.py` spins up a local HTTP server that serves the fixtures, then runs
the real `scrape()` against it — so the request construction, pagination, de-duplication
and CSV writing are all exercised without touching the live site.

> **Note on the committed sample.** `samples/mdcomputers_external-harddrive_FROM-FIXTURES.csv`
> was generated from the test fixtures, not from a live run — it is committed to show the
> exact output shape. Run the command above to produce real data.

---

## Task 2 — S&P 500 companies by founding year

```bash
cd shell
./sp500_companies.sh                      # table, oldest first
./sp500_companies.sh -r -n 15             # 15 newest
./sp500_companies.sh -f csv -o out.csv
./sp500_companies.sh -e                   # sort by original founding year
./sp500_companies.sh -u ./constituents.csv  # use a local file
```

```
COMPANY                                 LOCATION                     FOUNDED
----------------------------------------------------------------------------
BNY Mellon                              New York City, New York      1784
State Street Corporation                Boston, Massachusetts        1792
Colgate-Palmolive                       New York City, New York      1806
Hartford (The)                          Hartford, Connecticut        1810
Bunge Global                            Chesterfield, Missouri       1818
...
```

Full output: [`samples/sp500_by_year.txt`](samples/sp500_by_year.txt) (503 companies).

### Options

| Flag | Meaning |
|------|---------|
| `-u URL\|FILE` | source CSV — a URL or a local path |
| `-o FILE` | write to a file instead of stdout |
| `-f FORMAT` | `table` (default), `csv`, `tsv` |
| `-n N` | keep only the first N rows after sorting |
| `-r` | reverse (newest first) |
| `-e` | sort by the *earliest* year mentioned |
| `-h` | help |

Exit codes: `0` success, `1` usage/download error, `2` the CSV lacked the expected columns.

### Why this isn't `cut -d, -f2,5,8 | sort`

The obvious one-liner gives wrong answers on this file, in three separate ways:

1. **`Headquarters Location` is always a quoted field containing a comma** —
   `"Saint Paul, Minnesota"`. Splitting on commas shifts every column after it.
2. **`Founded` is sometimes quoted *and* contains a comma.** Carrier Global:
   `"2020 (1915, United Technologies spinoff)"`. So even counting from the right fails.
3. **`Founded` is often not a bare year** — `2013 (1888)`, `2004 (1865 / 1909)`,
   `2005 (Molson 1786, Coors 1873)`. A lexical sort puts these in the wrong place, and
   a numeric sort on the raw string is ambiguous about *which* year it should use.

So the script carries a small RFC-4180-aware CSV splitter written in `awk` — it tracks
quote state character by character and unescapes `""` to `"` — and resolves columns
**by header name rather than by position**, so a new column added upstream won't break it.

For sorting it extracts the first 4-digit year from `Founded` by default; `-e` takes the
smallest year mentioned instead, which is the useful reading for a spinoff or a merger
(`2013 (1888)` → AbbVie's predecessor Abbott, 1888). Rows with no year at all become
`N/A` and sort last rather than pretending to be year 0.

Only `bash`, `awk`, `sort`, `cut` and `curl`/`wget` are used — no Python, no `csvkit`,
and no dependency on `column(1)` (the table formatter is a two-pass `awk` that computes
its own widths). `shellcheck`-clean.

### Tests

```bash
cd shell
./tests/run_tests.sh
```

Runs against `tests/fixture_tricky.csv`, which packs in every trap: a comma inside a
quoted `Founded`, a comma inside a quoted company name, escaped `""` quotes, a
`2013 (1888)`-style value, and a missing year.

---

## Running everything

```bash
pip install -r requirements.txt
python python/tests/test_parser.py
python python/tests/test_integration.py
shell/tests/run_tests.sh
```
