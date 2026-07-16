# Changelog

Real, dated engineering history — not a resume gloss. Each entry is a real change with real
before/after evidence, kept even when a result is a mixed/honest finding rather than a clean win.
See `bench/results/summary.md` and the README's Honesty Notes for full methodology on any entry
below.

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
