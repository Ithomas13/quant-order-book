#!/usr/bin/env bash
# End-to-end CI check: build, correctness tests, benchmark smoke test,
# Python bindings smoke test, agent-loop smoke test. Run this before every
# commit — nothing ships red. Fast by design (small N, short iteration
# counts) so it's cheap to run after every change; scripts/run_benchmarks.sh
# is the separate, slower, full-scale benchmark run for real numbers.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

pass() { echo "  [PASS] $1"; }
fail() { echo "  [FAIL] $1"; exit 1; }

echo "== 1/5 C++ build =="
make clean >/dev/null
make all
pass "C++ build"

echo
echo "== 2/5 C++ correctness tests =="
./build/test_order_book || fail "correctness tests"
pass "correctness tests"

echo
echo "== 3/5 Benchmark smoke test (small N, just checking it runs and produces sane output) =="
SYNTH_OUT=$(./build/bench_engine synth 5000 1 0.3)
echo "$SYNTH_OUT" | grep -q "allocator overflow allocs: 0" || fail "synthetic benchmark sanity"
pass "synthetic benchmark smoke test"

echo
echo "== 4/5 Python bindings smoke test =="
if [ -f "python/build_ext.sh" ] && [ -d "research/.venv" ]; then
    bash python/build_ext.sh >/dev/null
    research/.venv/bin/python python/test_bindings.py || fail "pybind11 bindings smoke test"
    pass "pybind11 bindings smoke test"
else
    echo "  [SKIP] pybind11 bindings not built yet"
fi

echo
echo "== 5/5 Agent loop smoke test (tiny run, real code path, not full-scale) =="
if [ -d "research/.venv" ] && [ -f "research/signal_agent.py" ]; then
    TESTCSV="data/ci_smoke_trades.csv"
    if [ ! -f "$TESTCSV" ]; then
        research/.venv/bin/python scripts/make_smoke_csv.py "$TESTCSV"
    fi
    research/.venv/bin/python research/signal_agent.py --csv "$TESTCSV" --iterations 2 \
        --log research/ci_smoke_log.jsonl || fail "agent loop smoke test"
    pass "agent loop smoke test"
else
    echo "  [SKIP] agent loop not present yet"
fi

echo
echo "ALL CI CHECKS PASSED"
