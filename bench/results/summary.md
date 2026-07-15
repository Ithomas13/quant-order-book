# Benchmark Summary (Reproducible)

Every number below comes from `./scripts/run_benchmarks.sh`, which rebuilds and reruns the
correctness suite and both benchmarks from scratch. Raw output from one such run is committed
in `latest_run.txt`; environment is in `environment.txt`. Re-run it yourself to verify.

## Methodology note on variance

These numbers were measured on a shared development laptop (not an isolated/pinned benchmark
box), using `std::chrono::steady_clock` around each call — so the exact figures move run to run
by roughly 10-15% due to OS scheduling noise, thermal state, and background processes. The
figures below are the honest range across multiple runs (5M-order synthetic benchmark, seed 42,
cancel ratio 0.3), not a single cherry-picked best run. The **direction and relative size** of the
naive-vs-pooled gap was consistent across every run.

## Synthetic benchmark: naive heap allocation vs. pooled arena allocation

Same generated order-event sequence (same seed) run twice — once with `HeapNodeAllocator`
(one `new`/`delete` per order node) and once with `PoolNodeAllocator` (preallocated arena,
O(1) free-list reuse). This isolates the order-node allocator as the only variable; both arms
now also benefit from the price-level map optimization below, so this table measures the
order-node allocator's effect on top of that.

| Metric | Naive (heap) | Pooled (arena) | Change |
|---|---|---|---|
| Throughput | ~10.3M-13.2M ops/sec | ~12.5M-15.3M ops/sec | **higher, and a higher ceiling (up to 15.3M)** |
| Mean latency | ~62-82 ns | ~52-66 ns | **~15-20% lower** |
| p99.9 latency (tail) | ~625-1041 ns | ~334-625 ns | **tighter and more consistent, though noisier than the pre-map-pool measurement below** |

The most defensible, interesting finding is still the **tail-latency consistency gap**, not just
the mean — the pooled allocator's p99.9 stays in a materially tighter band than the naive
allocator's across repeated runs. For a matching engine, a predictable tail is often more valuable
than a slightly better average.

## Second optimization pass: pooling the price-level map's own node churn

The previous pass (order-node pooling, above) deliberately left one thing alone: every time a
price level is created or fully emptied, `std::map`'s own internal red-black-tree node gets
allocated/freed via the system allocator — a cost independent of, and until this pass untouched
by, the order-node pool. `include/lob/map_allocator.hpp` adds a second, generic pooled STL
allocator (`PoolSTLAllocator<T>`) and applies it to `bids_`/`asks_` (shared, since both sides have
identical node layout) and to the order-id lookup map. This was the specific "next optimization
target" this file previously flagged as identified-but-not-implemented — now implemented and
measured, not just planned.

**Before → after** (same 5M-order synthetic benchmark, 5 runs each, honest ranges — not a single
cherry-picked run):

| Metric | Before (order-node pool only) | After (+ map-node pool) | Change |
|---|---|---|---|
| Naive throughput | ~10.7M-11.3M ops/sec | ~10.3M-13.2M ops/sec | higher ceiling, ~8% average gain |
| Pooled throughput | ~12.7M-13.2M ops/sec | ~12.5M-15.3M ops/sec | higher ceiling, ~10% average gain, **peak 15.3M vs previous peak 13.4M (+14%)** |
| Naive mean latency | ~75-82 ns | ~62-82 ns | lower on average |
| Pooled mean latency | ~61-64 ns | ~52-66 ns | lower on average, faster peak |

**Honest caveat on the tail:** p99.9 got *noisier* after this change (wider observed range) even
though the mean/throughput clearly improved. The likely mechanism: the free list's own backing
`std::vector<T*>` can itself reallocate under sustained growth, which is a real, if rare,
allocation event that shows up as an occasional latency outlier — a `reserve()` call was added at
`OrderBook` construction to pre-size it and reduce this, but it did not fully eliminate the extra
noise. This is disclosed rather than smoothed over: the throughput/mean-latency win is real and
worth having, but don't claim a uniform tail-latency improvement from this specific pass — that
claim belongs to the first (order-node pooling) pass only.

## Real-data replay: Binance BTCUSDT aggTrades, 2026-07-10

865,233 real executed trades (Binance spot aggTrades, a full UTC day, free public data,
`data.binance.vision`) replayed as aggressor order flow against a seeded, periodically-replenished
synthetic resting book (see `bench/csv_replay.hpp` for the exact, honestly-documented replay
methodology — this is real trade prints driving realistic price/qty/arrival patterns, not a full
L2/L3 book reconstruction, which Binance does not give away for free). Uses the pooled arena
allocator plus the map-node pool (both optimization passes).

| Metric | Value |
|---|---|
| Real events replayed | 865,233 |
| Matched top-of-book | 464,861 (53.7%) |
| Throughput | ~14.1M-14.5M orders/sec (was ~13.1M before the map-pool pass) |
| Mean latency | ~46-48 ns (was ~52-53 ns before) |
| p99 latency | ~417 ns |

## What these numbers do and don't claim

- They claim: two real, reproducible, measured optimizations (order-node allocation strategy,
  then price-level/lookup-map allocation strategy), each isolated to one variable, and a real
  engine successfully processing a full day of real market trade prints at higher throughput than
  before.
- They do not claim: HFT-grade nanosecond latency competitive with production trading systems
  (this runs on a laptop with `std::chrono`-measured wall-clock latency including profiling
  overhead, not a pinned-core, kernel-bypass, hardware-timestamped production environment), and
  they do not claim PnL, alpha, or trading performance — this is matching-engine throughput/latency,
  not a trading strategy result.
- They do not claim a uniform tail-latency win from the second (map-pool) pass — see the honest
  caveat above.
- Next optimization target identified but not yet implemented: the free list's own `std::vector<T*>`
  growth is the suspected source of the residual tail-latency noise; replacing it with a fixed-size
  ring/stack that never reallocates (instead of `reserve()`-and-hope) is the next real profiling
  target, not yet claimed as done.
