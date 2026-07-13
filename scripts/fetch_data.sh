#!/usr/bin/env bash
# Downloads one day of real, free Binance spot aggTrades data (no API key
# required) used by `bench_engine real`. Raw CSVs are gitignored (too large
# to commit) — re-run this script to reproduce them.
set -euo pipefail

SYMBOL="${1:-BTCUSDT}"
DATE="${2:-2026-07-10}"
OUT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/data"

URL="https://data.binance.vision/data/spot/daily/aggTrades/${SYMBOL}/${SYMBOL}-aggTrades-${DATE}.zip"
ZIP_PATH="${OUT_DIR}/${SYMBOL}-aggTrades-${DATE}.zip"

mkdir -p "$OUT_DIR"
echo "Fetching ${URL}"
curl -sS --max-time 60 -o "$ZIP_PATH" "$URL"
unzip -o "$ZIP_PATH" -d "$OUT_DIR"
echo "Done: ${OUT_DIR}/${SYMBOL}-aggTrades-${DATE}.csv"
