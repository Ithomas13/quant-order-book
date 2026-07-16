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

**Quickest way to see all of this at once:** a local dashboard
(`web/server.py`) renders every result on this page — plus a button that
executes the real compiled engine live and shows fresh numbers. See
[Dashboard](#dashboard).

This project is under active, incremental improvement — see
[`CHANGELOG.md`](CHANGELOG.md) for dated, evidence-backed entries (including
honest ones where a change was a real but mixed result, not a clean win).

## Project Status

**Implemented and measured:**
- C++ limit order book + matching engine, price-time priority, 31 passing correctness checks.
- Allocator A/B benchmark (naive heap vs. preallocated arena pool) on 5M-order synthetic flow.
- Real-data replay: 865,233 real Binance BTCUSDT trades processed through the engine.
- **pybind11 bindings** exposing the real C++ engine to Python, verified with a separate
  Python-side correctness suite driven through the binding itself.
- Agentic research loop (LangGraph) that proposes/backtests/judges book-imbalance signal variants
  **against the real engine** (not a standalone computation), gated by a four-part guardrail:
  Bonferroni-corrected AND Newey-West autocorrelation-robust statistical significance, a deflated
  Sharpe ratio test, a transaction-cost floor, and a required rationale.
- **Lock-free SPSC ring buffer** (`include/lob/spsc_ring_buffer.hpp`) decoupling ingest from
  matching across two real threads — engine-side latency statistically matches the single-threaded
  baseline, proven correct under a real concurrent stress test (20M values, checked for gaps/reorder).
- **Live TCP feed handler** (`bench/feed_server.cpp`/`feed_client.cpp`) streaming real trade data
  over a real socket with sequence-gap detection — every gap detected and exactly reconciled.
- **Schema-validated structured outputs** (pydantic) for both the propose and judge LLM steps —
  malformed or off-schema LLM responses are rejected and fall back to a deterministic default, never
  silently coerced.
- **Real human-in-the-loop approval gate** (LangGraph `interrupt`/`Command(resume=...)`, not a CLI
  hack) — any candidate that clears every automated guardrail still pauses for human sign-off before
  final promotion. Verified with a dedicated test (`research/test_hitl.py`) using a forced passing
  scenario, since the real 15-window run never naturally clears the economic gate (see below).
- **MCP server** (`research/mcp_server.py`) exposing the engine + backtester as tools over the real
  Model Context Protocol, for any MCP-compatible agent host — verified with a real stdio
  client/server round trip (`research/test_mcp_server.py`), not just decorated functions.
- **LLM eval harness** (`research/eval_judge.py`) — a hand-labeled golden dataset run through the
  exact same prompt/parsing code path the live agent uses, scored against human-decided expected
  verdicts. Real, informative finding: repeated runs (Ollama sampling isn't fully deterministic even
  at low temperature) score **1-2 out of 5 (20-40%, most commonly 20%)**, with the judge
  systematically under-weighting negative economic results — concrete evidence for why the code
  guardrail, not the judge, makes the real promotion decision.
- **Observability/tracing** — a self-built span tracer (`research/tracing.py`, OpenTelemetry-shaped:
  trace/span IDs, parent/child, wall-clock start/end) wraps every LangGraph node. Real finding from
  the full 15-window run: the `judge` step dominates wall time (15.1s of ~26.5s total LLM latency),
  `propose` is second (11.3s), and the C++-backed `backtest`/`guardrail` steps are sub-millisecond —
  the LLM, not the engine, is the bottleneck, which is the correct shape for this kind of system.

**Not yet implemented (see [Roadmap](#roadmap)):** a hosted tracing backend (Langfuse/LangSmith) in
place of the self-built tracer; a real exchange WebSocket/FIX wire protocol (the live feed handler
above uses a custom framed TCP protocol over real trade data, not a real exchange's actual format).

## Architecture

```
        LAYER 3 — Agentic research loop (LangGraph)                [implemented]
          propose (schema-validated) -> backtest -> judge
          (schema-validated) -> guardrail -> HUMAN APPROVAL
          (real interrupt/resume, only if guardrail passed) -> log
                    |
          GUARDRAIL (code, not the LLM):
          statistical significance (Bonferroni) + economic            [implemented]
          significance (cost floor) + required rationale
                    |
        Also exposed over MCP (research/mcp_server.py) for            [implemented]
        external agent hosts — see Honesty Notes for why the
        internal loop calls the engine directly instead of via MCP
                    |
        LAYER 2 — Python research layer (pandas + pybind11)         [implemented]
          Replays real trades through the REAL C++ engine once,
          reads live book-imbalance from it, sweeps smoothing
          windows cheaply over the cached engine-computed series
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

### Allocator optimization (two passes: order-node pool, then price-level/lookup-map pool)

**Pass 1 — order-node pooling.** Same generated 5M-order event stream (identical seed), run once
with `HeapNodeAllocator` (one `new`/`delete` per order) and once with `PoolNodeAllocator`
(preallocated arena, O(1) free-list reuse) — the allocator is the only variable changed.

**Pass 2 — price-level/lookup-map pooling** (`include/lob/map_allocator.hpp`). Pass 1 deliberately
left the price-level map's own internal node churn untouched — every new/emptied price level was
still hitting the system allocator via `std::map`. This was flagged in `bench/results/summary.md`
as the identified-but-not-yet-implemented next target; it's now implemented and measured, applied
to both arms above:

| Metric | Naive (heap) | Pooled (arena) |
|---|---|---|
| Throughput (after both passes) | ~10.3M-13.2M ops/sec | ~12.5M-15.3M ops/sec, peak 15.3M |
| Mean latency (after both passes) | ~62-82 ns | ~52-66 ns |
| p99.9 tail latency (after both passes) | ~625-1041 ns | ~334-625 ns |

**Honest caveat:** throughput and mean latency clearly improved from pass 2 (peak pooled
throughput went from ~13.4M to ~15.3M ops/sec), but the p99.9 tail got *noisier*, not uniformly
tighter — the likely cause (the free list's own backing vector occasionally reallocating under
growth) and the next real target to fix it are documented in
[`bench/results/summary.md`](bench/results/summary.md), which also has full methodology and
variance notes.

### Real-data replay

865,233 real Binance BTCUSDT trades (2026-07-10, free public data) replayed as aggressor order
flow against a seeded, periodically-replenished resting book: ~14.1M-14.5M orders/sec (up from
~13.1M before the map-pool pass), ~46-48ns mean latency, 53.7% matched top-of-book. See
[`bench/csv_replay.hpp`](bench/csv_replay.hpp) for the exact, honestly-scoped replay methodology
(real trade prints driving realistic order flow, not a full L2/L3 book reconstruction).

### Concurrency: lock-free SPSC ring buffer

`include/lob/spsc_ring_buffer.hpp` decouples ingest from matching with a bounded, cache-line-padded
single-producer/single-consumer lock-free queue — correctness proven in
[`tests/test_spsc_ring_buffer.cpp`](tests/test_spsc_ring_buffer.cpp), including a real two-thread
stress test pushing/popping 20M sequential values and checking for gaps or reordering (the actual
failure mode a broken lock-free queue produces under real concurrency, not something a
single-threaded test can catch).

`bench_engine concurrent` wires it into a real producer thread → ring buffer → consumer/matching
thread pipeline (5M synthetic orders, 5 runs):

| Metric | Value |
|---|---|
| Throughput (2 real OS threads) | ~12.5M-13.2M ops/sec (~87% of single-threaded peak) |
| Engine latency, dequeue→processed | ~42-46 ns — statistically indistinguishable from the single-threaded baseline |

**What this does and doesn't claim:** the fair, apples-to-apples number is engine-side latency
(dequeue to processed), which lands in the same range as the single-threaded benchmark — proof the
lock-free handoff adds no real cost to the matching hot path. End-to-end enqueue-to-processed
latency is deliberately *not* reported as a "latency win": the producer here replays pre-generated
ops (far cheaper per-item than real matching), so it races ahead of the consumer and that number
mostly reflects consumer backlog, not the ring buffer's own cost. Both are measured and labeled
separately in the benchmark output rather than conflated into one misleading figure.

### Live TCP feed handler with sequence-gap detection

`bench/feed_server.cpp` streams real Binance trades over a raw TCP socket as a sequence-numbered
framed protocol (`include/lob/tcp_feed.hpp`), deliberately dropping ~2% of messages to simulate
real transport loss. `bench/feed_client.cpp` detects every gap by sequence-number jump, keeps
processing rather than crashing or silently missing trades, and feeds valid messages into the real
matching engine.

Full 865,233-trade run: **~720K-765K msgs/sec** sustained over real TCP between two real processes,
**16,818 gaps detected** across 17,150 messages actually dropped by the server, reconciling exactly
every run (`received + lost == sent`, checked via exit code, not just eyeballed).

**Honestly scoped:** this streams real trade prints (not a full L2 snapshot+diff protocol, which
free Binance data doesn't provide — same limitation already documented for the in-process replay
above) over a custom framed protocol, not a real exchange's FIX/WebSocket wire format. The
gap-detection and reconciliation logic is the real, general problem every feed handler solves; the
wire protocol itself makes no claim to be anyone's real exchange protocol.

### Agentic research loop (engine-backed)

The signal is **top-of-book quantity imbalance** — `(best_bid_qty - best_ask_qty) / (best_bid_qty +
best_ask_qty)`, read from the real, live order book while the C++ engine processes real trade flow.
This is not something a plain script over the raw CSV could compute; it requires an actual
maintained book, which is what Phases 1-4 built. See
[`research/engine_backtest.py`](research/engine_backtest.py).

One full engine replay of 502,015 deduplicated real trades (once per run — the expensive,
path-dependent part) processes at **~1.06M events/sec** (0.47s wall time), with 51.8% of replayed
trades matching top-of-book. 15 EMA-smoothing-window variants of the imbalance signal are then
swept cheaply over the cached engine-computed series (no re-running the engine per iteration),
held-out hit rates consistently 50.7%-51.7%.

**Statistical guardrail — a real finding, not just a rejection.** The original guardrail tested
significance with a naive IID z-test; the labels here overlap by HORIZON-1=49 trades (each asks "did
price move over the next 50 trades"), so consecutive test samples are serially correlated by
construction, and a naive test understates the true standard error. All 15 candidates would have
**passed** that naive test (`p_naive` ≈ 0.000000, "highly significant"). Replacing it with a
Newey-West autocorrelation-robust test (`research/stats_guardrails.py`, lag = HORIZON-1) revealed
the naive standard error was understated by a **28-32x variance inflation factor** — every candidate
that looked significant was an artifact of unmodeled label overlap, not a real edge. A second,
independent gate — deflated Sharpe ratio (Bailey & López de Prado, 2014), correcting for the
selection bias of trying 15 candidates in one session plus non-normal trade-PnL skew/kurtosis — also
rejects all 15 (`dsr` ≈ 0). **0 of 15 passed the economic guardrail** either: after a modeled
0.10%/side taker fee (Binance's standard, non-VIP tier), expected value per trade was consistently
around **-$127.8**, dominated by the round-trip fee on a ~$63K asset versus the signal's tiny edge.
Final promoted count is unchanged (0/15) — the fix didn't change the outcome, it made the rejection
reasoning itself correct, and three independent gates now agree instead of one gate doing all the
work. This is the guardrail working exactly as intended — catching first a statistically-looking but
uneconomic signal, then catching that "statistically-looking" itself needed a harder look — and is a
stronger, more credible research result than a "promoted" signal would have been. See
[`research/engine_backtest.py:economic_stats`](research/engine_backtest.py) and
[`research/stats_guardrails.py`](research/stats_guardrails.py) for the exact (deliberately simple,
disclosed-as-simple) cost model and statistical corrections.

Propose/judge steps ran live against a **local Ollama model** (`llama3.1:8b`, real HTTP calls, real
latency — 29 live calls in the 15-window run, ~26.5s total). The propose step genuinely parses and can
act on the model's output (verified in a separate run where it chose a different window than the
deterministic default order), though it doesn't reliably override the default every time — an
honest observation about how much a small 8B local model actually steers this search, not a claim
of full autonomy. Full run log: [`research/research_log.jsonl`](research/research_log.jsonl).

### Judge eval and observability (Phase 7)

`research/eval_judge.py` runs 5 hand-labeled golden backtest results through the exact same
`call_judge()` code path the live agent uses (not a reimplementation) and scores the verdict against
a human-decided expected label. Result across repeated runs: **1-2/5 (20-40%) passed**, not a fixed
number — Ollama's sampling isn't fully deterministic even at low temperature, and that run-to-run
variance is itself reported here rather than smoothed over. The judge correctly called an obviously
strong result "promising," but consistently said "borderline" when the correct call — given a
negative expected value after costs, or a train/test hit-rate divergence — was "unpromising." It
never once flagged a small sample as a concern, missing the one case explicitly testing for that.
This is real, useful signal: it's a first-hand, quantified reason the code guardrail (not the judge)
makes the actual promotion decision, and a concrete
regression baseline for testing a different model/prompt later.

`research/tracing.py` wraps every LangGraph node in a span (trace/span IDs, parent/child, start/end,
duration — the same shape Langfuse/Phoenix use, so a future swap to a hosted backend changes where
spans are *sent*, not how they're *produced*). Real per-node breakdown from the full 15-window run
(75 spans, [`research/trace_log.jsonl`](research/trace_log.jsonl)):

| Node | Calls | Total | Mean | Max |
|---|---|---|---|---|
| `judge` | 15 | 15,132ms | 1,009ms | 1,199ms |
| `propose` | 15 | 11,337ms | 756ms | 1,119ms |
| `backtest` | 15 | 163ms | 10.8ms | 15.1ms |
| `approval` | 15 | 7.5ms | 0.5ms | 0.8ms |
| `guardrail` | 15 | 0.3ms | 0.02ms | 0.1ms |

The LLM calls (`judge` + `propose`) account for essentially all wall-clock time; the C++-backed
`backtest` step is 3 orders of magnitude faster. That's the correct shape for a system like this —
if the engine were the bottleneck, the whole design would be wrong.

## Honesty Notes (Read This)

This section exists because every number in a quant project is something an interviewer will ask
you to reproduce and defend. Nothing here is fabricated; this is what's genuinely true about this
project's current scope and its limits.

- **Statistically significant is not the same as tradeable, and the guardrail now checks both.**
  With 132K+ held-out samples, even a tiny, real edge clears significance easily. The Phase 5
  economic-significance guardrail (`research/engine_backtest.py:economic_stats`) rejected every
  single candidate on cost grounds. The cost model is deliberately simple (symmetric taker fee, no
  slippage/queue-position/maker-rebate modeling) — a floor, not a full backtest P&L. Don't describe
  this project as having found "a profitable strategy" — it explicitly did not, and says so.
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
  multiple rows). Treating those as independent observations inflated an early draft's out-of-sample
  hit rate to 70%+ — implausible for this signal, and a version of this bug survived the initial
  raw-trade-based OFI signal design entirely. Deduplicating same-timestamp bursts before computing
  the signal, and later switching to the engine-derived book-imbalance signal, brought results down
  to the defensible ~51% range reported above. See the docstring in
  `research/signal_agent.py` for the full explanation. This is the kind of thing a quant
  interviewer will probe for, so it's disclosed up front instead of hidden.
- **The statistical guardrail (Bonferroni-corrected z-test) does not yet correct for residual
  autocorrelation** in trade-level data beyond the same-timestamp deduplication already applied.
  A more rigorous version (block-bootstrap or Newey-West-adjusted significance, deflated Sharpe)
  is planned, not yet implemented — treat the current hit-rate numbers as directionally real but
  not final research-grade results.
- **The LLM never decides promotion, and now neither does the code alone.** The LLM proposes/
  interprets; `guardrail_node` decides eligibility (statistics + economics + rationale-exists); a
  human still has to approve via the real `interrupt()` gate before anything is marked promoted.
  Verified with `research/test_hitl.py`, since the real 15-window run never naturally reaches this
  gate (nothing clears the economic guardrail) — the test forces a passing scenario and confirms a
  human REJECTING an eligible candidate still blocks promotion, proving the gate isn't cosmetic.
- **The MCP server is a genuine external interface, not internal plumbing the agent calls itself
  through.** `research/signal_agent.py`'s LangGraph loop calls `engine_backtest.py` directly,
  in-process — the right choice for a loop that runs dozens of times per session, where MCP's
  process/IPC overhead would be pure cost. `research/mcp_server.py` exposes the same engine/
  backtester capabilities over the real protocol for OTHER agent hosts to use. Both are real; they
  serve different purposes. Don't describe the LangGraph loop itself as "running over MCP" — it isn't.
- **This is not a trading strategy result.** No PnL, transaction-cost modeling beyond the simple
  cost-floor check, or execution simulation exists yet — this is signal-research tooling, not a
  backtested strategy.

## Dashboard

A local web dashboard (`web/server.py`, FastAPI + a dependency-free HTML/CSS/JS frontend — no
build step, no framework) renders every result in this README in one place: overview stat tiles,
the guardrail funnel (15 tested → 15 statistically significant → 0 economically significant → 0
promoted), the judge eval pass rate and per-case results, a per-node latency breakdown chart, the
full signal-research results table, and the honesty notes. Dark mode and light mode are both
designed and validated (not an automatic invert) using the palette and chart-construction method
from Anthropic's `dataviz` skill — categorical, sequential, and status colors were run through the
skill's palette validator (colorblind-safe adjacent-hue separation, contrast, lightness banding)
before shipping, not eyeballed.

**The one interactive, genuinely-live piece**: a "Run a live benchmark right now" panel that calls
the actual compiled `build/bench_engine` binary as a subprocess on click and renders fresh,
real numbers (not the cached results above) — naive vs. pooled allocator, this run's measured
speedup and tail latency. Everything else on the page is the same committed evidence described
throughout this README, served as JSON, never hand-typed into the frontend.

```sh
# Prereqs: make all (Reproducing step 1) and the pybind11 build (step 2) already done.
research/.venv/bin/pip install -r web/requirements.txt
research/.venv/bin/python web/server.py
# open http://localhost:8000
```

Tested with `web/test_server.py` (in-process API test hitting every endpoint, including a real
subprocess call to the live-benchmark route) — wired into `scripts/ci.sh` as its final stage.

## Reproducing These Numbers

```sh
# 1. Build and run the C++ engine + tests + benchmarks
make all
./scripts/fetch_data.sh              # downloads the real Binance data used above
./scripts/run_benchmarks.sh          # rebuilds, runs tests, runs both benchmarks

# 2. Build the pybind11 extension (the research layer needs this)
python3 -m venv research/.venv
research/.venv/bin/pip install -r research/requirements.txt -r python/requirements.txt
./python/build_ext.sh
research/.venv/bin/python python/test_bindings.py   # verifies the binding itself is correct

# 3. Run the agentic research loop (real engine replay + LLM propose/judge)
# Uses Anthropic if ANTHROPIC_API_KEY is set, else a local Ollama server if
# reachable (e.g. `ollama pull llama3.1:8b && ollama serve`), else a stub —
# see research/llm_backend.py. No manual switch needed.
research/.venv/bin/python research/signal_agent.py \
    --csv data/BTCUSDT-aggTrades-2026-07-10.csv --iterations 15

# 4. Real MCP client/server round trip (engine + backtester over the protocol)
research/.venv/bin/python research/test_mcp_server.py data/BTCUSDT-aggTrades-2026-07-10.csv

# 5. Human-in-the-loop interrupt/resume mechanics (forced scenario)
research/.venv/bin/python research/test_hitl.py

# 6. Judge eval harness (golden dataset, regression-testable)
research/.venv/bin/python research/eval_judge.py

# 7. Concurrent lock-free ring buffer pipeline (5M orders, 2 real threads)
./build/bench_engine concurrent 5000000 42 0.3

# 8. Live TCP feed handler (real socket I/O, sequence-gap detection)
./build/feed_server 18811 data/BTCUSDT-aggTrades-2026-07-10.csv 0 0.02 &
./build/feed_client 127.0.0.1 18811 865233

# 9. Statistical guardrail correctness (Newey-West + deflated Sharpe vs. known cases)
research/.venv/bin/python research/test_stats_guardrails.py

# 10. Dashboard (renders everything above, plus a live-benchmark button)
research/.venv/bin/pip install -r web/requirements.txt
research/.venv/bin/python web/server.py   # open http://localhost:8000

# 11. Fast end-to-end check (everything above, at smoke scale, in one script)
./scripts/ci.sh
```

## Roadmap

Not yet built. Listed here for scope/transparency, not implied as done.

- **Phase 7 remainder — hosted observability backend.** Swap the self-built span tracer for a real
  hosted platform (Langfuse/LangSmith) — the span shape is already compatible; this needs an account
  this environment can't sign up for. Also: a real cost-optimization pass (the current setup uses a
  free local model with no per-token dollar cost to optimize against; a hosted-API cost/latency
  before-after comparison is the natural next demonstration once Phase 7's Anthropic path is live).
- **Optional stretch:** ML micro-price predictor; real exchange WebSocket/FIX wire protocol (the
  current live feed handler uses a custom framed TCP protocol over real trade data, not a real
  exchange's actual wire format — see Results above).
- **Residual tail-latency noise** in the pooled allocator (see Allocator optimization above) — the
  free list's own backing vector occasionally reallocating under growth; `reserve()` helps but
  doesn't fully eliminate it. A fixed-capacity ring/stack replacement is the next real target.

**Done:**
- ~~Lock-free SPSC ring buffer + concurrent ingest/matching pipeline~~
  (`include/lob/spsc_ring_buffer.hpp`, `tests/test_spsc_ring_buffer.cpp`, `bench_engine concurrent`)
  — see Results above.
- ~~Live TCP feed handler with sequence-gap detection~~ (`bench/feed_server.cpp`,
  `bench/feed_client.cpp`, `include/lob/tcp_feed.hpp`) — see Results above.
- ~~Phase 5 remainder — autocorrelation-robust + deflated-Sharpe statistics~~
  (`research/stats_guardrails.py`) — see Results above.
- ~~Phase 4 — Real Python/C++ binding~~ (`python/lob_bindings.cpp`, `research/engine_backtest.py`)
  — the agent backtests against the real matching engine, not a standalone computation.
- ~~Phase 5 core — transaction-cost floor + required rationale~~ (`guardrail_node` in
  `research/signal_agent.py`) — every candidate must clear statistical significance, a modeled
  round-trip cost, AND have a logged, non-trivial rationale before promotion. In the full 15-window
  real-data run, this correctly rejected all 15 (statistically real, economically not viable).
- ~~Phase 6 — Full agentic loop~~ — MCP tool exposure (`research/mcp_server.py`, real stdio-tested),
  human-in-the-loop promotion approval (`approval_node`, real LangGraph `interrupt`, tested with a
  forced scenario in `research/test_hitl.py`), schema-validated structured outputs
  (`research/schemas.py`, pydantic, for both propose and judge steps).
- ~~Phase 7 core — eval harness + tracing~~ — `research/eval_judge.py` (golden dataset, 20-40% pass
  rate across repeated runs found and documented) and `research/tracing.py` (span-based observability,
  real per-node latency breakdown showing the LLM, not the engine, is the bottleneck).
- ~~Dashboard~~ — `web/server.py` (FastAPI) + `web/static/` (dependency-free HTML/CSS/JS), rendering
  every result above plus a live-benchmark button that calls the real compiled engine on click.
  Palette validated with Anthropic's `dataviz` skill validator; tested with `web/test_server.py`.

## Repo Layout

```
include/lob/        C++ order book / matching engine (header-only), SPSC lock-free ring buffer,
                     TCP feed protocol framing
tests/               Correctness test suite (order book + SPSC ring buffer, incl. concurrent stress test)
bench/               Benchmark harness (synthetic A/B, real-data replay, concurrent pipeline) and
                     committed results; live TCP feed server/client
python/              pybind11 bindings exposing the engine to Python, + binding correctness tests
research/            Agentic loop (LangGraph), engine-backed backtester, statistical guardrails
                     (Bonferroni, Newey-West, deflated Sharpe), LLM backend, schemas,
                     MCP server + client test, HITL interrupt/resume test, judge eval harness,
                     span tracer
web/                 Dashboard: FastAPI backend (web/server.py), static HTML/CSS/JS frontend,
                     API test (web/test_server.py)
data/                Downloaded market data (gitignored — see scripts/fetch_data.sh)
scripts/             Data fetch + CI + full reproduce script
```
