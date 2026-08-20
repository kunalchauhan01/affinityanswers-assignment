#!/usr/bin/env bash
#
# sp500_companies.sh
#
# Given the S&P 500 constituents CSV, print each company's name, headquarters
# location and founding year, sorted by year.
#
# Source CSV:
#   https://raw.githubusercontent.com/datasets/s-and-p-500-companies/refs/heads/main/data/constituents.csv
#
# Why this isn't a one-line `cut -d,`:
#   * "Headquarters Location" is a quoted field that always contains a comma
#     ("Saint Paul, Minnesota"), so splitting on commas shifts every column.
#   * "Founded" is sometimes quoted AND contains a comma, e.g. Carrier Global:
#         "2020 (1915, United Technologies spinoff)"
#   * "Founded" is not always a bare year: "2013 (1888)", "2004 (1865 / 1909)".
#   So the script carries a small RFC-4180-aware CSV parser written in awk, and
#   resolves columns by header name rather than by position.
#
# Usage:
#   ./sp500_companies.sh                 # table, oldest first
#   ./sp500_companies.sh -f csv -o out.csv
#   ./sp500_companies.sh -r -n 20        # 20 newest
#   ./sp500_companies.sh -e              # sort by original founding year
#   ./sp500_companies.sh -u ./local.csv  # use a local file instead of the URL
#
# Exit codes:
#   0  success
#   1  usage error, download failure, or unreadable input
#   2  the CSV did not contain the expected columns
#
set -euo pipefail

readonly DEFAULT_URL="https://raw.githubusercontent.com/datasets/s-and-p-500-companies/refs/heads/main/data/constituents.csv"
readonly PROGNAME="${0##*/}"

SOURCE="$DEFAULT_URL"
OUTPUT=""
FORMAT="table"
LIMIT=0
REVERSE=0
EARLIEST=0

TMPDIR_SELF=""
# Must end with a success status: this runs as an EXIT trap under `set -e`,
# where a non-zero last command would clobber the script's real exit code.
cleanup() {
    if [[ -n "$TMPDIR_SELF" && -d "$TMPDIR_SELF" ]]; then
        rm -rf "$TMPDIR_SELF"
    fi
    return 0
}
trap cleanup EXIT

die() { printf '%s: %s\n' "$PROGNAME" "$*" >&2; exit 1; }

usage() {
    cat <<EOF
$PROGNAME - list S&P 500 companies with location and founding year, sorted by year.

Options:
  -u URL|FILE   source CSV (default: the datasets.io S&P 500 constituents file)
  -o FILE       write to FILE instead of stdout
  -f FORMAT     table | csv | tsv           (default: table)
  -n N          keep only the first N rows after sorting
  -r            reverse order (newest first)
  -e            sort by the earliest year mentioned, i.e. the original founding
                year of a predecessor company ("2013 (1888)" sorts as 1888)
  -h            show this help

Examples:
  $PROGNAME
  $PROGNAME -r -n 15
  $PROGNAME -f csv -o sp500_by_year.csv
EOF
}

while getopts ":u:o:f:n:erh" opt; do
    case "$opt" in
        u) SOURCE="$OPTARG" ;;
        o) OUTPUT="$OPTARG" ;;
        f) FORMAT="$OPTARG" ;;
        n) LIMIT="$OPTARG" ;;
        e) EARLIEST=1 ;;
        r) REVERSE=1 ;;
        h) usage; exit 0 ;;
        :) die "option -$OPTARG requires an argument (try -h)" ;;
        \?) die "unknown option -$OPTARG (try -h)" ;;
    esac
done

case "$FORMAT" in
    table|csv|tsv) ;;
    *) die "invalid format '$FORMAT' (expected table, csv or tsv)" ;;
esac
[[ "$LIMIT" =~ ^[0-9]+$ ]] || die "-n expects a non-negative integer, got '$LIMIT'"

TMPDIR_SELF="$(mktemp -d "${TMPDIR:-/tmp}/sp500.XXXXXX")"
readonly RAW="$TMPDIR_SELF/constituents.csv"
readonly ROWS="$TMPDIR_SELF/rows.tsv"
readonly SORTED="$TMPDIR_SELF/sorted.tsv"

# --------------------------------------------------------------------------- #
# 1. Fetch (or copy) the CSV
# --------------------------------------------------------------------------- #
fetch() {
    local src="$1" dest="$2"

    if [[ -f "$src" ]]; then
        cp -- "$src" "$dest"
        return
    fi

    if command -v curl >/dev/null 2>&1; then
        curl --fail --silent --show-error --location --retry 3 --retry-delay 2 \
             --max-time 60 --output "$dest" -- "$src" \
            || die "download failed: $src"
    elif command -v wget >/dev/null 2>&1; then
        wget --quiet --tries=3 --timeout=60 --output-document="$dest" -- "$src" \
            || die "download failed: $src"
    else
        die "neither curl nor wget is available"
    fi

    [[ -s "$dest" ]] || die "downloaded file is empty: $src"
}

fetch "$SOURCE" "$RAW"

# --------------------------------------------------------------------------- #
# 2. Parse the CSV and emit: sortkey <TAB> name <TAB> location <TAB> founded
# --------------------------------------------------------------------------- #
awk -v earliest="$EARLIEST" '
    # --- RFC-4180-ish splitter: honours quoted fields and "" escapes -------- #
    function csv_split(line, out,    i, n, ch, nxt, field, inq, len) {
        n = 0; field = ""; inq = 0; len = length(line)
        for (i = 1; i <= len; i++) {
            ch = substr(line, i, 1)
            if (inq) {
                if (ch == "\"") {
                    nxt = substr(line, i + 1, 1)
                    if (nxt == "\"") { field = field "\""; i++ }
                    else { inq = 0 }
                } else { field = field ch }
            } else {
                if (ch == "\"")      { inq = 1 }
                else if (ch == ",")  { out[++n] = field; field = "" }
                else                 { field = field ch }
            }
        }
        out[++n] = field
        return n
    }

    function trim(s) { gsub(/^[ \t\r]+|[ \t\r]+$/, "", s); return s }

    # First 4-digit year in the string, e.g. "2013 (1888)" -> 2013
    function first_year(s,    y) {
        if (match(s, /[0-9][0-9][0-9][0-9]/))
            return substr(s, RSTART, RLENGTH) + 0
        return 0
    }

    # Smallest 4-digit year in the string, e.g. "2013 (1888)" -> 1888
    function earliest_year(s,    rest, y, best) {
        best = 0; rest = s
        while (match(rest, /[0-9][0-9][0-9][0-9]/)) {
            y = substr(rest, RSTART, RLENGTH) + 0
            if (best == 0 || y < best) best = y
            rest = substr(rest, RSTART + RLENGTH)
        }
        return best
    }

    NR == 1 {
        n = csv_split($0, head)
        for (i = 1; i <= n; i++) col[trim(head[i])] = i

        c_name = col["Security"]
        c_loc  = col["Headquarters Location"]
        c_year = col["Founded"]

        if (!c_name || !c_loc || !c_year) {
            print "ERROR: expected columns Security / Headquarters Location / Founded" > "/dev/stderr"
            print "       header was: " $0 > "/dev/stderr"
            exit 2
        }
        next
    }

    # Skip blank lines; a record can legitimately span lines only if a quoted
    # field contains a newline, which this dataset does not do.
    /^[[:space:]]*$/ { next }

    {
        n = csv_split($0, f)
        if (n < c_year) next

        name    = trim(f[c_name])
        loc     = trim(f[c_loc])
        founded = trim(f[c_year])
        if (name == "") next

        year = earliest ? earliest_year(founded) : first_year(founded)
        # Unknown years sort last rather than pretending to be year 0.
        key  = (year == 0) ? 999999 : year
        if (founded == "") founded = "N/A"

        printf "%d\t%s\t%s\t%s\n", key, name, loc, founded
    }
' "$RAW" > "$ROWS"

[[ -s "$ROWS" ]] || die "no data rows parsed from $SOURCE"

# --------------------------------------------------------------------------- #
# 3. Sort by year, drop the sort key, apply -n
# --------------------------------------------------------------------------- #
# Primary key = year (numeric), secondary = company name so ties are stable.
year_key="-k1,1n"
if (( REVERSE )); then
    year_key="-k1,1nr"
fi
sort_flags=(-t $'\t' "$year_key" "-k2,2")

LC_ALL=C sort "${sort_flags[@]}" "$ROWS" | cut -f2- > "$SORTED"

if (( LIMIT > 0 )); then
    head -n "$LIMIT" "$SORTED" > "$SORTED.tmp"
    mv "$SORTED.tmp" "$SORTED"
fi

# --------------------------------------------------------------------------- #
# 4. Render
# --------------------------------------------------------------------------- #
render() {
    case "$FORMAT" in
        tsv)
            printf 'Company\tLocation\tFounded\n'
            cat "$SORTED"
            ;;
        csv)
            # Re-quote anything containing a comma, quote or space-padded text.
            awk -F'\t' '
                function q(s) {
                    if (s ~ /[",]/) { gsub(/"/, "\"\"", s); return "\"" s "\"" }
                    return s
                }
                BEGIN { print "Company,Location,Founded" }
                { print q($1) "," q($2) "," q($3) }
            ' "$SORTED"
            ;;
        table)
            # Two passes so the columns line up without needing `column(1)`.
            awk -F'\t' '
                NR == FNR {
                    if (length($1) > w1) w1 = length($1)
                    if (length($2) > w2) w2 = length($2)
                    next
                }
                FNR == 1 {
                    if (w1 < 7) w1 = 7
                    if (w2 < 8) w2 = 8
                    printf "%-*s  %-*s  %s\n", w1, "COMPANY", w2, "LOCATION", "FOUNDED"
                    for (i = 0; i < w1 + w2 + 11; i++) printf "-"
                    printf "\n"
                }
                { printf "%-*s  %-*s  %s\n", w1, $1, w2, $2, $3 }
            ' "$SORTED" "$SORTED"
            ;;
    esac
}

if [[ -n "$OUTPUT" ]]; then
    render > "$OUTPUT"
    printf '%s: wrote %d companies to %s\n' "$PROGNAME" "$(wc -l < "$SORTED")" "$OUTPUT" >&2
else
    render
fi
