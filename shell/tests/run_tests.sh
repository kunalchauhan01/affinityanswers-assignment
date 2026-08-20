#!/usr/bin/env bash
#
# Tests for sp500_companies.sh, run against a small fixture CSV that contains
# every quoting trap the real dataset has (commas inside quoted fields, escaped
# double quotes, non-numeric "Founded" values, and a missing year).
#
# Usage: ./tests/run_tests.sh      (from the shell/ directory or anywhere)
#
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$HERE/../sp500_companies.sh"
FIXTURE="$HERE/fixture_tricky.csv"

pass=0
fail=0

check() {
    local name="$1" expected="$2" actual="$3"
    if [[ "$expected" == "$actual" ]]; then
        printf 'ok    %s\n' "$name"
        pass=$((pass + 1))
    else
        printf 'FAIL  %s\n' "$name"
        printf '      expected: %s\n' "$expected"
        printf '      actual:   %s\n' "$actual"
        fail=$((fail + 1))
    fi
}

[[ -x "$SCRIPT" ]] || { echo "sp500_companies.sh is not executable"; exit 1; }

# --------------------------------------------------------------------------- #
# 1. A comma inside a quoted "Founded" field must not shift the columns.
# --------------------------------------------------------------------------- #
actual="$("$SCRIPT" -u "$FIXTURE" -f tsv | awk -F'\t' '$1 == "Carrier Global" { print $2 "|" $3 }')"
check "comma inside quoted Founded field" \
    'Palm Beach Gardens, Florida|2020 (1915, United Technologies spinoff)' \
    "$actual"

# --------------------------------------------------------------------------- #
# 2. Escaped double quotes ("") unescape to a single quote.
# --------------------------------------------------------------------------- #
actual="$("$SCRIPT" -u "$FIXTURE" -f tsv | awk -F'\t' 'NR > 1 && $1 ~ /Escaped/ { print $1 }')"
check 'escaped "" unescapes' 'Escaped "Quotes" Corp' "$actual"

# --------------------------------------------------------------------------- #
# 3. A comma inside a quoted company name survives.
# --------------------------------------------------------------------------- #
actual="$("$SCRIPT" -u "$FIXTURE" -f tsv | awk -F'\t' '$1 ~ /^Quote/ { print $1 "|" $3 }')"
check "comma inside quoted company name" 'Quote, Inc.|1999' "$actual"

# --------------------------------------------------------------------------- #
# 4. Default sort is by the first year in "Founded", ascending.
# --------------------------------------------------------------------------- #
actual="$("$SCRIPT" -u "$FIXTURE" -f tsv | tail -n +2 | cut -f1 | paste -sd'|' -)"
check "default sort by first year" \
    'BNY Mellon|Escaped "Quotes" Corp|3M|Quote, Inc.|AbbVie|Carrier Global|No Year Co' \
    "$actual"

# --------------------------------------------------------------------------- #
# 5. -e sorts by the earliest year mentioned (the predecessor company).
# --------------------------------------------------------------------------- #
actual="$("$SCRIPT" -u "$FIXTURE" -e -f tsv | tail -n +2 | cut -f1 | head -3 | paste -sd'|' -)"
check "-e uses the earliest year" 'BNY Mellon|AbbVie|Escaped "Quotes" Corp' "$actual"

# --------------------------------------------------------------------------- #
# 6. A blank "Founded" becomes N/A and sorts last, not as year 0.
# --------------------------------------------------------------------------- #
actual="$("$SCRIPT" -u "$FIXTURE" -f tsv | tail -n1)"
check "missing year sorts last as N/A" "$(printf 'No Year Co\tBoise, Idaho\tN/A')" "$actual"

# --------------------------------------------------------------------------- #
# 7. -r reverses the order.
# --------------------------------------------------------------------------- #
actual="$("$SCRIPT" -u "$FIXTURE" -r -f tsv | tail -n +2 | head -1 | cut -f1)"
check "-r puts the unknown-year row first" 'No Year Co' "$actual"

# --------------------------------------------------------------------------- #
# 8. -n limits the number of data rows (header excluded).
# --------------------------------------------------------------------------- #
actual="$("$SCRIPT" -u "$FIXTURE" -n 3 -f tsv | tail -n +2 | wc -l | tr -d ' ')"
check "-n limits data rows" '3' "$actual"

# --------------------------------------------------------------------------- #
# 9. CSV output is valid CSV that re-parses to the same values.
# --------------------------------------------------------------------------- #
if command -v python3 >/dev/null 2>&1; then
    actual="$("$SCRIPT" -u "$FIXTURE" -f csv | python3 -c '
import csv, sys
rows = list(csv.reader(sys.stdin))
assert rows[0] == ["Company", "Location", "Founded"], rows[0]
carrier = [r for r in rows if r[0] == "Carrier Global"][0]
print("%d|%s|%s" % (len(rows) - 1, carrier[1], carrier[2]))
')"
    check "csv output re-parses correctly" \
        '7|Palm Beach Gardens, Florida|2020 (1915, United Technologies spinoff)' \
        "$actual"
else
    printf 'skip  csv output re-parses correctly (python3 not found)\n'
fi

# --------------------------------------------------------------------------- #
# 10. A CSV without the expected headers fails loudly instead of silently.
#     Exit code 2 = malformed input data (1 = usage / IO error).
# --------------------------------------------------------------------------- #
bad="$(mktemp)"
printf 'Foo,Bar\n1,2\n' > "$bad"
"$SCRIPT" -u "$bad" >/dev/null 2>&1
check "missing columns exits 2" '2' "$?"
rm -f "$bad"

# --------------------------------------------------------------------------- #
# 11. An invalid -f value is rejected.
# --------------------------------------------------------------------------- #
"$SCRIPT" -u "$FIXTURE" -f nonsense >/dev/null 2>&1
check "invalid format rejected" '1' "$?"

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[[ "$fail" -eq 0 ]]
