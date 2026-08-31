# Changelog

Real, dated engineering history — not a resume gloss. Each entry is a real change with real
before/after evidence, kept even when a result is a mixed/honest finding rather than a clean win.
See `bench/results/summary.md` and the README's Honesty Notes for full methodology on any entry
below.

## 2026-08-30 — Unified live pipeline: FIX parsing, SPSC ring buffer, and the matching engine as one connected system

Before this pass, three of the project's core subsystems each had their own isolated demo instead
of running together: `bench_engine concurrent` drove the SPSC ring buffer with synthetic
data and no FIX/network involved at all; `feed_client.cpp` parsed real FIX over TCP but called
`submitLimit()` back-to-back on the same thread, so the ring buffer was never in that path either;
and the Python research layer computed book imbalance through a third, separate in-process replay.
Real subsystems, but not a real end-to-end simulation.

- **`include/lob/replay_session.hpp`**: extracted the seed/replenish-liquidity bookkeeping that
  `bench_engine.cpp`'s real-data replay had inline, so it's shared logic instead of duplicated per
  call site.
- **`bench/feed_client.cpp` rewritten as the actual unified pipeline**: a network thread connects to
  `feed_server`, parses the live FIX 4.4 stream, detects sequence gaps and checksum failures, and
  pushes each parsed trade onto a bounded `SPSCRingBuffer<TimestampedTrade>`
  (`include/lob/pipeline_types.hpp`). A separate matching thread pops from that buffer and applies
  every trade to the real `OrderBook<PoolNodeAllocator>`, reporting the same queue-wait vs.
  engine-latency breakdown `bench_engine`'s synthetic `concurrent` mode reports — now measured on
  live network+FIX data instead of a synthetic feed — and appending one JSONL record per processed
  trade (pre-trade top-of-book imbalance, price, side, matched) to an optional output file.
- **Real full-scale run** against the same 865,233-row BTCUSDT dataset used elsewhere in this repo:
  848,083 messages received, 17,150 dropped (16,818 gaps, all reconciled exactly via exit code),
  455,622 matched top-of-book (53.7%), ~487K msgs/sec wall-clock throughput including real network
  I/O and FIX parsing, ~78 ns mean engine (dequeue-to-processed) latency — directly comparable to
  the ~42-46 ns synthetic-data number on the same allocator, the difference attributable to real
  book state depth, not pipeline overhead.
- **`research/load_pipeline_output.py` + `research/run_from_pipeline.py`**: the Python research
  layer can now run the identical Newey-West / deflated-Sharpe EMA sweep
  (`research/engine_backtest.py:backtest_engine_signal`) against the unified pipeline's own JSONL
  output instead of only a separate in-process replay. Deliberately did not rewire
  `signal_agent.py`/`ml_predictor.py`/`mcp_server.py` onto this path — they depend on
  `run_engine_replay`'s fast in-process pybind11 call for per-iteration agent-loop speed, and
  forcing them onto a separately-built C++ binary's file output would be a regression for that use
  case, not a unification. Real finding running the sweep against the full 848,083-trade pipeline
  output: naive p-values all ≈0, but 35-37x Newey-West variance inflation pushes every corrected
  p-value above the Bonferroni threshold, and the best window's deflated Sharpe is 0.000 — the same
  conclusion the in-process path reaches, now independently reproduced through the network+FIX+SPSC
  path.
- **`research/test_pipeline_output.py`**: unit tests for the JSONL loader (imbalance sign/magnitude,
  divide-by-zero → NaN not a crash, price-scale conversion, schema validation).
- CI: 14 stages → 15 (the live-feed smoke step now asserts JSONL output was produced, and a new
  step runs the pipeline-output loader's tests plus a full guardrail-sweep smoke run against that
  same CI-generated JSONL). Full 15-stage `scripts/ci.sh` reran green with all optional dependencies
  installed before this entry was written.

## 2026-07-16 — Real FIX protocol and an ML predictor, held to the same guardrails

Two more items closed from the ongoing improvement list, plus a real GitHub Actions CI workflow
and repo housekeeping (MIT LICENSE, a real passing CI badge, a README "At a Glance" section).

- **Real FIX 4.4 wire protocol** (`include/lob/fix_protocol.hpp`), replacing the earlier
  fixed-size binary struct framing on the live feed handler. Real tags (BeginString, BodyLength,
  MsgSeqNum, MDEntryPx, MDEntrySize, Side, mod-256 CheckSum), real SOH delimiters, real
  BodyLength/checksum computation — not placeholder values. `FixReader` handles the genuine
  streaming-parse problem a fixed-size struct never had to: a message split across multiple reads,
  or multiple messages batched into one read. `tests/test_fix_protocol.cpp` (17 checks) proves
  this against a real AF_UNIX socketpair: round-trip fidelity, checksum-corruption rejection,
  fragmented-write reassembly, batched-message ordering.
  Honest cost, disclosed not hidden: throughput dropped from ~720-765K to ~427-461K msgs/sec on
  the same real 865K-trade dataset — FIX's verbose text encoding is genuinely more expensive to
  parse than a fixed binary struct, which is exactly why production HFT feeds use compact binary
  encodings (ITCH, SBE) instead of FIX at high volume.
- **ML micro-price predictor** (`research/ml_predictor.py`), engineering 6 features from the
  already-computed engine replay series, strict time-ordered 60/20/20 split (no shuffling),
  scaler fit on train only, two model families compared on validation only, test touched exactly
  once. Its predictions are routed through the identical guardrail functions the EMA sweep
  uses (`research/stats_guardrails.py`) — no separate, more lenient bar for an ML signal.
  Real, more interesting finding than the EMA sweep produced: gradient boosting reaches 59.77%
  test accuracy (AUC 0.64) and becomes the first candidate anywhere in this project to survive
  the Newey-West-robust significance test (13.09x variance inflation corrected for) — a genuine,
  non-spurious edge. Still correctly rejected on economic grounds (ev/trade ≈ -$126.45, deflated
  Sharpe ≈ 0): real signal, still not tradeable. `research/test_ml_predictor.py` (11 checks)
  verifies the leakage-prevention logic itself, including a regime-shift test proving the feature
  scaler is actually fit on the train split and not the full dataset.
- **GitHub Actions CI** (`.github/workflows/ci.yml`): runs the actual `scripts/ci.sh` on a fresh
  runner (no pre-existing venv/build state) on every push/PR — a real status badge, not a claimed
  one. Fixed a real bug this surfaced: the judge eval harness exited nonzero when no live LLM
  backend was reachable (the guaranteed case on an Actions runner), which would have made the
  badge permanently red for an infrastructure reason unrelated to code correctness; it now exits
  0/SKIPPED for that case and reserves nonzero for actual problems.
- MIT `LICENSE`, and a README "At a Glance" section + badges so the first screen shows quantified
  substance before a reader scrolls into the detailed sections.
- CI: 12 stages → 14 (added FIX protocol correctness and ML predictor leakage tests + smoke run).

## 2026-07-15 — Concurrency, live networking, and statistical rigor (stretch-goal pass)

Closed all three items the README's Roadmap had listed as "not yet built": lock-free concurrency,
live market-data feed handling, and autocorrelation-robust/deflated-Sharpe significance testing.

- **Lock-free SPSC ring buffer** (`include/lob/spsc_ring_buffer.hpp`): decouples order ingest from
  matching across two real threads. `tests/test_spsc_ring_buffer.cpp` proves correctness with a
  real two-thread stress test (20M sequential values, checked for gaps/reordering), not just
  single-threaded logic checks. `bench_engine concurrent`: ~12.5M-13.2M ops/sec sustained across 2
  threads, engine-side (dequeue-to-processed) latency ~42-46ns — statistically indistinguishable
  from the single-threaded baseline. End-to-end enqueue-to-processed latency is deliberately NOT
  reported as a "latency win": the synthetic producer here is far cheaper per-item than real
  matching, so it races ahead and that number mostly reflects consumer backlog, not the ring
  buffer's own cost — both are measured and labeled separately, not conflated.
- **Live TCP feed handler** (`bench/feed_server.cpp`, `bench/feed_client.cpp`,
  `include/lob/tcp_feed.hpp`): two real processes over a real socket, not a mock. The server streams
  real Binance trades with ~2% intentional message drop (simulating real transport loss); the client
  detects every gap by sequence-number jump and reconciles exactly (`received + lost == sent`,
  checked via exit code). Full 865K-trade run: ~720K-765K msgs/sec, 16,818 gaps detected across
  17,150 dropped messages, exact reconciliation every run.
- **Statistical guardrail rigor** (`research/stats_guardrails.py`): the original guardrail's z-test
  assumed IID outcomes, but labels overlap by 49 trades (HORIZON-1), so consecutive test samples are
  serially correlated by construction. Added Newey-West (HAC) robust significance and a deflated
  Sharpe ratio (Bailey & López de Prado, 2014). Real finding: **all 15 candidates from the original
  15-window run would have passed the naive test** (p_naive ≈ 0.000000) — the naive standard error
  was understated by a 27.9x-32.4x variance inflation factor from the unmodeled overlap. None pass
  the corrected test. Final promoted count is unchanged (0/15) — the fix corrected the rejection
  *reasoning*, not the outcome: three independent gates now reject every candidate instead of one
  gate (economic) doing all the work. Correctness verified against known synthetic cases in
  `research/test_stats_guardrails.py` before trusting it on real data.
- CI: 9 stages → 12 (added ring-buffer correctness, live-feed reconciliation, and stats-guardrail
  correctness). Full fresh-clone verification (clone, build, venv, pybind11 extension, full CI) done
  before committing.

## 2026-07-13 — Price-level/lookup-map pooling (second optimization pass)

Implemented `include/lob/map_allocator.hpp`: a generic pooled STL allocator applied to the
price-level maps (`bids_`/`asks_`) and the order-id lookup map, closing the gap this project's own
docs had flagged as the next real optimization target (price-level map node churn, previously
untouched by the first, order-node-only, allocator pass).

- Synthetic benchmark: peak pooled throughput 13.4M → **15.3M ops/sec** (+14% peak); naive and
  pooled mean latency both improved ~15-20%.
- Real-data replay (865K Binance trades): 13.1M → **14.1M-14.5M orders/sec**.
- Real-data replay via the Python/pybind11 path (used by the research agent): 1.03M → **1.10M
  events/sec**.
- Honest caveat, not hidden: p99.9 tail latency got *noisier* from this pass (wider observed
  range) even though throughput/mean improved — likely the free list's own backing vector
  occasionally reallocating under growth. A `reserve()` call was added at construction to mitigate
  it; it helped but didn't fully eliminate the extra noise. Next target: replace the free list's
  `std::vector<T*>` with a fixed-capacity structure that never reallocates.
- Correctness: all 31 hand-worked tests still pass, unchanged. Full CI (9 stages, including the
  Python bindings, MCP server, HITL, agent loop, judge eval, and dashboard) reran green before and
  after.
- Dashboard: the "Allocator tail-latency gain" stat tile was retired in favor of "Peak engine
  throughput" — a clean ratio no longer honestly summarized this pass's result (see the tile's
  code comment in `web/static/app.js`), so the tile was changed rather than the number massaged to
  fit the old framing.

## 2026-07-12 — Initial build (Phases 1-7)

C++ order book/matching engine with price-time priority; order-node allocator A/B (heap vs.
pooled arena); real Binance data replay; pybind11 bindings; LangGraph agentic research loop
against a real local LLM (Ollama); three-gate promotion guardrail (statistical, economic,
human-in-the-loop); MCP tool server; judge eval harness; span-based tracing; FastAPI + vanilla-JS
dashboard. See git history for the full phase-by-phase build (commits from this date forward).
