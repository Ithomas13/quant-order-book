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

echo "== 1/15 C++ build =="
make clean >/dev/null
make all
pass "C++ build"

echo
echo "== 2/15 C++ correctness tests =="
./build/test_order_book || fail "correctness tests"
pass "correctness tests"

echo
echo "== 3/15 SPSC lock-free ring buffer correctness (incl. concurrent stress test) =="
./build/test_spsc_ring_buffer || fail "SPSC ring buffer tests"
pass "SPSC ring buffer tests"

echo
echo "== 4/15 FIX 4.4 protocol correctness (round-trip, checksum corruption, split/batched reads) =="
./build/test_fix_protocol || fail "FIX protocol tests"
pass "FIX protocol tests"

echo
echo "== 5/15 Benchmark smoke test (small N, just checking it runs and produces sane output) =="
SYNTH_OUT=$(./build/bench_engine synth 5000 1 0.3)
echo "$SYNTH_OUT" | grep -q "allocator overflow allocs: 0" || fail "synthetic benchmark sanity"
CONC_OUT=$(./build/bench_engine concurrent 5000 1 0.3)
echo "$CONC_OUT" | grep -q "throughput" || fail "concurrent benchmark sanity"
pass "synthetic + concurrent benchmark smoke test"

echo
echo "== 6/15 Unified live pipeline: FIX 4.4 over TCP -> SPSC ring buffer -> matching engine =="
TESTCSV="data/ci_smoke_trades.csv"
if [ ! -f "$TESTCSV" ] && [ -d "research/.venv" ]; then
    research/.venv/bin/python scripts/make_smoke_csv.py "$TESTCSV"
fi
PIPELINE_JSONL="/tmp/pipeline_ci_smoke.jsonl"
rm -f "$PIPELINE_JSONL"
if [ -f "$TESTCSV" ]; then
    EXPECTED=$(wc -l < "$TESTCSV" | tr -d ' ')
    PORT=$((18800 + RANDOM % 500))
    ./build/feed_server "$PORT" "$TESTCSV" 0 0.02 >/tmp/feed_server_ci.log 2>&1 &
    SERVER_PID=$!
    sleep 0.3
    ./build/feed_client 127.0.0.1 "$PORT" "$EXPECTED" "$PIPELINE_JSONL" \
        || fail "unified pipeline (gap reconciliation mismatch)"
    wait "$SERVER_PID" || true
    [ -s "$PIPELINE_JSONL" ] || fail "unified pipeline produced no JSONL output"
    pass "unified live pipeline (gap detection reconciled exactly, JSONL output produced)"
else
    echo "  [SKIP] no smoke CSV available"
fi

echo
echo "== 7/15 Pipeline JSONL output: loader correctness + statistical guardrail sweep smoke run =="
if [ -f "research/test_pipeline_output.py" ] && [ -d "research/.venv" ]; then
    (cd research && ../research/.venv/bin/python test_pipeline_output.py) || fail "pipeline output loader tests"
    if [ -s "$PIPELINE_JSONL" ]; then
        research/.venv/bin/python research/run_from_pipeline.py "$PIPELINE_JSONL" >/dev/null \
            || fail "run_from_pipeline.py smoke run"
    fi
    pass "pipeline output loader tests + guardrail sweep smoke run"
else
    echo "  [SKIP] pipeline output loader tests not present yet"
fi

echo
echo "== 8/15 Python bindings smoke test =="
if [ -f "python/build_ext.sh" ] && [ -d "research/.venv" ]; then
    bash python/build_ext.sh >/dev/null
    research/.venv/bin/python python/test_bindings.py || fail "pybind11 bindings smoke test"
    pass "pybind11 bindings smoke test"
else
    echo "  [SKIP] pybind11 bindings not built yet"
fi

echo
echo "== 9/15 Human-in-the-loop interrupt/resume test (forced scenario, real LangGraph mechanics) =="
if [ -f "research/test_hitl.py" ] && [ -d "research/.venv" ]; then
    research/.venv/bin/python research/test_hitl.py || fail "HITL interrupt/resume test"
    pass "HITL interrupt/resume test"
else
    echo "  [SKIP] HITL test not present yet"
fi

echo
echo "== 10/15 MCP server test (real stdio client/server round trip) =="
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
echo "== 11/15 Statistical guardrail correctness (Newey-West + deflated Sharpe vs. known synthetic cases) =="
if [ -f "research/test_stats_guardrails.py" ] && [ -d "research/.venv" ]; then
    (cd research && ../research/.venv/bin/python test_stats_guardrails.py) || fail "stats guardrail tests"
    pass "stats guardrail tests"
else
    echo "  [SKIP] stats guardrail tests not present yet"
fi

echo
echo "== 12/15 ML micro-price predictor: leakage tests + smoke run (small CSV) =="
if [ -f "research/test_ml_predictor.py" ] && [ -d "research/.venv" ]; then
    (cd research && ../research/.venv/bin/python test_ml_predictor.py) || fail "ML predictor leakage tests"
    TESTCSV="data/ci_smoke_trades.csv"
    if [ ! -f "$TESTCSV" ]; then
        research/.venv/bin/python scripts/make_smoke_csv.py "$TESTCSV"
    fi
    research/.venv/bin/python research/ml_predictor.py --csv "$TESTCSV" --out /tmp/ml_predictor_ci.json \
        || fail "ML predictor smoke run"
    pass "ML predictor leakage tests + smoke run"
else
    echo "  [SKIP] ML predictor not present yet"
fi

echo
echo "== 13/15 Agent loop smoke test (tiny run, real code path, not full-scale) =="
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
echo "== 14/15 Judge eval harness (golden dataset, informational — does not gate on LLM reasoning quality) =="
if [ -f "research/eval_judge.py" ] && [ -d "research/.venv" ]; then
    research/.venv/bin/python research/eval_judge.py || fail "judge eval harness failed to run"
    pass "judge eval harness ran (see pass rate above — informational, not a hard gate)"
else
    echo "  [SKIP] judge eval harness not present yet"
fi

echo
echo "== 15/15 Dashboard API test (in-process, includes a real live-benchmark subprocess call) =="
if [ -f "web/test_server.py" ] && [ -d "research/.venv" ]; then
    research/.venv/bin/pip show fastapi >/dev/null 2>&1 || research/.venv/bin/pip install --quiet -r web/requirements.txt
    research/.venv/bin/python web/test_server.py || fail "dashboard API test"
    pass "dashboard API test"
else
    echo "  [SKIP] dashboard not present yet"
fi

echo
echo "ALL CI CHECKS PASSED"
