# Changelog

Real, dated engineering history — not a resume gloss. Each entry is a real change with real
before/after evidence, kept even when a result is a mixed/honest finding rather than a clean win.
See `bench/results/summary.md` and the README's Honesty Notes for full methodology on any entry
below.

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
