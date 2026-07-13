#!/usr/bin/env bash
# Rebuilds and reruns every committed benchmark, so every number in the
# README/resume is a one-command reproduce away — the truthfulness
# guardrail from the project plan, made runnable.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

make clean >/dev/null
make all

echo "=== Correctness tests ==="
./build/test_order_book

echo
echo "=== Synthetic benchmark (naive vs pooled allocator) ==="
./build/bench_engine synth 5000000 42 0.3

CSV="data/BTCUSDT-aggTrades-2026-07-10.csv"
if [ -f "$CSV" ]; then
    echo
    echo "=== Real Binance data replay ==="
    ./build/bench_engine real "$CSV" 0
else
    echo
    echo "(Skipping real-data replay: run scripts/fetch_data.sh first to download $CSV)"
fi
