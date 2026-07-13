# quant-order-book

A low-latency C++ limit order book and matching engine, plus an agentic
research loop that searches for trading signals against real market data —
gated by a real statistical guardrail, not the LLM's opinion.

> An agentic quant research platform: an AI research loop that proposes and
> validates trading-signal variants against a C++ matching engine, gated by
> an out-of-sample, multiple-testing-corrected significance test.

This README is split into **Implemented** (built, measured, reproducible
today) and **Roadmap** (planned, not yet built) on purpose — see
[Project Status](#project-status) before taking any number here at face
value. Every number below can be regenerated with one command; see
[Reproducing These Numbers](#reproducing-these-numbers).

## Project Status

**Implemented and measured:**
- C++ limit order book + matching engine, price-time priority, 31 passing correctness checks.
- Allocator A/B benchmark (naive heap vs. preallocated arena pool) on 5M-order synthetic flow.
- Real-data replay: 865,233 real Binance BTCUSDT trades processed through the engine.
- V1 agentic research loop (LangGraph): proposes/backtests/judges order-flow-imbalance signal
  variants against real trade data, gated by a Bonferroni-corrected out-of-sample significance test.

**Not yet implemented (see [Roadmap](#roadmap)):** the agent does not yet call the compiled C++
engine directly (it backtests via a standalone Python/pandas computation over the same real data —
see [Honesty Notes](#honesty-notes-read-this)); MCP tool exposure; human-in-the-loop promotion UI;
eval harness; observability/tracing; live market-data feed handling.

## Architecture

```
        LAYER 3 — Agentic research loop (LangGraph)                [V1 implemented]
          propose window -> backtest -> LLM interprets -> log
                    |
          STATISTICAL GUARDRAIL (code, not the LLM):
          Bonferroni-corrected out-of-sample significance test      [implemented]
                    |
        LAYER 2 — Python research layer (pandas)                    [V1: standalone, not yet
          OFI signal construction, train/test split, hit-rate stats  bound to the C++ engine]
                    |
        LAYER 1 — C++ core (the hot path)                           [implemented]
          Order book: price levels + intrusive linked list
          Matching engine: price-time priority
          O(1) cancel via order-id hash map
          Pluggable node allocator (heap vs. preallocated arena)
                    |
        Market data: real Binance aggTrades replay (free, public)   [implemented]
```

## Results

### Engine correctness

31/31 hand-worked correctness checks pass (crossing, partial fills, price-time priority, cancel,
multi-level sweep, quantity reduction). See `tests/test_order_book.cpp`.

### Allocator optimization (naive heap vs. pooled arena)

Same generated 5M-order event stream (identical seed), run once with `HeapNodeAllocator`
(one `new`/`delete` per order) and once with `PoolNodeAllocator` (preallocated arena, O(1)
free-list reuse) — the allocator is the only variable changed.

| Metric | Naive (heap) | Pooled (arena) | Change |
|---|---|---|---|
| Throughput | ~10.3M-11.2M ops/sec | ~12.9M-13.4M ops/sec | ~15-25% higher |
| Mean latency | ~75-82 ns | ~61-64 ns | ~20% lower |
| p99.9 tail latency | ~790-1000 ns (noisy) | ~334-375 ns (tight) | **~2.3-2.7x tighter, far more consistent run to run** |

Full methodology, variance notes, and what these numbers do *not* claim: [`bench/results/summary.md`](bench/results/summary.md).

### Real-data replay

865,233 real Binance BTCUSDT trades (2026-07-10, free public data) replayed as aggressor order
flow against a seeded, periodically-replenished resting book: ~13.1M orders/sec, ~52ns mean
latency, 53.7% matched top-of-book. See [`bench/csv_replay.hpp`](bench/csv_replay.hpp) for the
exact, honestly-scoped replay methodology (real trade prints driving realistic order flow, not a
full L2/L3 book reconstruction).

### V1 agentic research loop

8-15 order-flow-imbalance lookback windows tested per run against 502,015 deduplicated real trade
events (see [Honesty Notes](#honesty-notes-read-this) for why deduplicated), all passing a
Bonferroni-corrected out-of-sample significance test — held-out hit rates ranged 50.4%-62.5%
across windows, with shorter windows showing a stronger (and more Bonferroni-robust) edge.
Propose/judge steps ran live against a **local Ollama model** (`llama3.1:8b`, real HTTP calls, real
latency — 29 live calls in one 15-window run). The propose step genuinely parses and can act on the
model's output (verified in a separate 8-window run where it chose window=50 second, deviating from
the deterministic default order), though across the full 15-window run it mostly reproduced the
deterministic ordering — an honest observation about how much a small 8B local model actually
steers this search, not a claim that it reliably overrides the default every time. Full run log:
[`research/research_log.jsonl`](research/research_log.jsonl).

## Honesty Notes (Read This)

This section exists because every number in a quant project is something an interviewer will ask
you to reproduce and defend. Nothing here is fabricated; this is what's genuinely true about V1's
scope and its limits.

- **The agent does not call the compiled C++ engine yet.** The V1 backtester is a standalone
  Python/pandas computation over the same real Binance data the C++ replay benchmark uses. Wiring
  the two together via `pybind11` is planned (Roadmap Phase 4), not done. Don't describe V1 as
  "the agent backtests against the C++ engine" — it doesn't yet.
- **LLM backend priority: Anthropic (if `ANTHROPIC_API_KEY` set) → local Ollama (if reachable) →
  deterministic stub** (`research/llm_backend.py`). No Anthropic key was available while building
  this, so committed runs used a local Ollama model (`llama3.1:8b`) live over HTTP — real calls,
  real latency, real (if imperfect) reasoning, not a mock. One observed judge-quality issue worth
  disclosing: the 8B local model once called a 132,266-sample test set "relatively small" — small
  local models can misjudge statistical scale even when grounded in real numbers, which is a
  concrete, first-hand reason the eval harness in Roadmap Phase 7 (calibrating the judge against
  the code guardrail's actual verdict) matters rather than being a box-checking exercise. Every
  record in `research_log.jsonl` / `llm_calls` has a mode field naming exactly which backend and
  model produced it — never assume.
- **A real methodology bug was found and fixed while building this**, and it's left documented
  rather than scrubbed from history: 42% of raw trade rows share the exact same microsecond
  timestamp as the previous row (one aggressive order sweeping several price levels, printed as
  multiple rows). Treating those as independent observations inflated the initial out-of-sample
  hit rate to 70%+ — implausible for this signal. Deduplicating same-timestamp bursts before
  computing the signal brought results to a defensible 50-62% range. See the docstring in
  `research/signal_agent.py` for the full explanation. This is the kind of thing a quant
  interviewer will probe for, so it's disclosed up front instead of hidden.
- **The statistical guardrail (Bonferroni-corrected z-test) does not yet correct for residual
  autocorrelation** in trade-level data beyond the same-timestamp deduplication already applied.
  A more rigorous version (block-bootstrap or Newey-West-adjusted significance, deflated Sharpe)
  is planned, not yet implemented — treat the current hit-rate numbers as directionally real but
  not final research-grade results.
- **The LLM never decides promotion.** It proposes which window to try and writes an
  interpretation. Promotion is decided entirely by the code guardrail in `guardrail_node`. This is
  deliberate: "trust the guardrails, not the agent."
- **This is not a trading strategy result.** No PnL, transaction-cost modeling, or execution
  simulation exists yet — this is signal-research tooling, not a backtested strategy.

## Reproducing These Numbers

```sh
# 1. Build and run the C++ engine + tests + benchmarks
make all
./scripts/fetch_data.sh              # downloads the real Binance data used above
./scripts/run_benchmarks.sh          # rebuilds, runs tests, runs both benchmarks

# 2. Run the AI v1 research loop
python3 -m venv research/.venv
research/.venv/bin/pip install -r research/requirements.txt
# Uses Anthropic if ANTHROPIC_API_KEY is set, else a local Ollama server if
# reachable (e.g. `ollama pull llama3.1:8b && ollama serve`), else a stub —
# see research/llm_backend.py. No manual switch needed.
research/.venv/bin/python research/signal_agent.py \
    --csv data/BTCUSDT-aggTrades-2026-07-10.csv --iterations 15

# 3. Fast end-to-end check (build + tests + smoke-scale bench + smoke-scale agent run)
./scripts/ci.sh
```

## Roadmap

Not yet built. Listed here for scope/transparency, not implied as done.

- **Phase 4 — Real Python/C++ binding.** Replace the standalone Python backtester with `pybind11`
  bindings directly against the compiled matching engine.
- **Phase 5 — Rigorous statistical guardrails.** Deflated Sharpe / proper multiple-testing
  correction beyond Bonferroni, autocorrelation-robust significance testing, transaction-cost floor,
  required written economic rationale per candidate.
- **Phase 6 — Full agentic loop.** MCP tool exposure (engine + backtester as agent tools),
  human-in-the-loop promotion approval, schema-validated structured signal outputs.
- **Phase 7 — Production-readiness layer.** LLM eval harness (golden dataset, regression evals,
  judge calibration against the guardrails) and observability/tracing (Langfuse/LangSmith) with
  cost/latency optimization.
- **Optional stretch:** live WebSocket/TCP market-data feed handler; ML micro-price predictor.

## Repo Layout

```
include/lob/        C++ order book / matching engine (header-only)
tests/               Correctness test suite
bench/               Benchmark harness (synthetic A/B + real-data replay) and committed results
research/            V1 agentic signal-research loop (LangGraph + pandas)
data/                Downloaded market data (gitignored — see scripts/fetch_data.sh)
scripts/             Data fetch + full reproduce script
```
