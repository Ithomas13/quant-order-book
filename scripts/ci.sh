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

echo "== 1/9 C++ build =="
make clean >/dev/null
make all
pass "C++ build"

echo
echo "== 2/9 C++ correctness tests =="
./build/test_order_book || fail "correctness tests"
pass "correctness tests"

echo
echo "== 3/9 Benchmark smoke test (small N, just checking it runs and produces sane output) =="
SYNTH_OUT=$(./build/bench_engine synth 5000 1 0.3)
echo "$SYNTH_OUT" | grep -q "allocator overflow allocs: 0" || fail "synthetic benchmark sanity"
pass "synthetic benchmark smoke test"

echo
echo "== 4/9 Python bindings smoke test =="
if [ -f "python/build_ext.sh" ] && [ -d "research/.venv" ]; then
    bash python/build_ext.sh >/dev/null
    research/.venv/bin/python python/test_bindings.py || fail "pybind11 bindings smoke test"
    pass "pybind11 bindings smoke test"
else
    echo "  [SKIP] pybind11 bindings not built yet"
fi

echo
echo "== 5/9 Human-in-the-loop interrupt/resume test (forced scenario, real LangGraph mechanics) =="
if [ -f "research/test_hitl.py" ] && [ -d "research/.venv" ]; then
    research/.venv/bin/python research/test_hitl.py || fail "HITL interrupt/resume test"
    pass "HITL interrupt/resume test"
else
    echo "  [SKIP] HITL test not present yet"
fi

echo
echo "== 6/9 MCP server test (real stdio client/server round trip) =="
if [ -f "research/test_mcp_server.py" ] && [ -d "research/.venv" ]; then
    TESTCSV="data/ci_smoke_trades.csv"
    if [ ! -f "$TESTCSV" ]; then
        research/.venv/bin/python scripts/make_smoke_csv.py "$TESTCSV"
    fi
    research/.venv/bin/python research/test_mcp_server.py "$TESTCSV" || fail "MCP server test"
    pass "MCP server test"
else
    echo "  [SKIP] MCP server not present yet"
fi

echo
echo "== 7/9 Agent loop smoke test (tiny run, real code path, not full-scale) =="
if [ -d "research/.venv" ] && [ -f "research/signal_agent.py" ]; then
    TESTCSV="data/ci_smoke_trades.csv"
    if [ ! -f "$TESTCSV" ]; then
        research/.venv/bin/python scripts/make_smoke_csv.py "$TESTCSV"
    fi
    research/.venv/bin/python research/signal_agent.py --csv "$TESTCSV" --iterations 2 \
        --log research/ci_smoke_log.jsonl --trace research/ci_smoke_trace.jsonl \
        || fail "agent loop smoke test"
    pass "agent loop smoke test"
else
    echo "  [SKIP] agent loop not present yet"
fi

echo
echo "== 8/9 Judge eval harness (golden dataset, informational — does not gate on LLM reasoning quality) =="
if [ -f "research/eval_judge.py" ] && [ -d "research/.venv" ]; then
    research/.venv/bin/python research/eval_judge.py || fail "judge eval harness failed to run"
    pass "judge eval harness ran (see pass rate above — informational, not a hard gate)"
else
    echo "  [SKIP] judge eval harness not present yet"
fi

echo
echo "== 9/9 Dashboard API test (in-process, includes a real live-benchmark subprocess call) =="
if [ -f "web/test_server.py" ] && [ -d "research/.venv" ]; then
    research/.venv/bin/pip show fastapi >/dev/null 2>&1 || research/.venv/bin/pip install --quiet -r web/requirements.txt
    research/.venv/bin/python web/test_server.py || fail "dashboard API test"
    pass "dashboard API test"
else
    echo "  [SKIP] dashboard not present yet"
fi

echo
echo "ALL CI CHECKS PASSED"
