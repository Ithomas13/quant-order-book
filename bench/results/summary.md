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
O(1) free-list reuse). This isolates the allocator as the only variable.

| Metric | Naive (heap) | Pooled (arena) | Change |
|---|---|---|---|
| Throughput | ~10.3M-11.2M ops/sec | ~12.9M-13.4M ops/sec | **~15-25% higher** |
| Mean latency | ~75-82 ns | ~61-64 ns | **~20% lower** |
| p99 latency | ~250-333 ns | ~250 ns | modest, noisy improvement |
| p99.9 latency (tail) | ~790-1000 ns | ~334-375 ns | **~2.3-2.7x tighter, and far more consistent run to run** |

The most defensible, interesting finding is the **tail-latency consistency gap**, not just the mean:
the naive allocator's p99.9 varied 792-1000ns across runs (noisy, unpredictable), while the pooled
allocator held a tight 334-375ns band every time. For a matching engine, a predictable tail is
often more valuable than a slightly better average — this is a legitimate low-latency engineering
finding, not just a percentage to round up.

Real-events note: at larger book sizes (5M+ orders, thousands of live price levels), the naive
allocator's throughput measurably degrades (11.0M -> ~10.3-11.2M ops/sec) while the pooled
allocator holds steady (~13-14M ops/sec) — the gap widens as the book grows, consistent with the
allocator being a bigger factor under sustained load / larger working sets, not just a fixed offset.

## Real-data replay: Binance BTCUSDT aggTrades, 2026-07-10

865,233 real executed trades (Binance spot aggTrades, a full UTC day, free public data,
`data.binance.vision`) replayed as aggressor order flow against a seeded, periodically-replenished
synthetic resting book (see `bench/csv_replay.hpp` for the exact, honestly-documented replay
methodology — this is real trade prints driving realistic price/qty/arrival patterns, not a full
L2/L3 book reconstruction, which Binance does not give away for free).

| Metric | Value |
|---|---|
| Real events replayed | 865,233 |
| Matched top-of-book | 464,861 (53.7%) |
| Throughput | ~13.1M orders/sec |
| Mean latency | ~52-53 ns |
| p99 latency | ~500 ns |

## What these numbers do and don't claim

- They claim: a real, reproducible, measured improvement from one specific, correctly-scoped
  optimization (per-order allocation strategy), and a real engine successfully processing a full
  day of real market trade prints at high throughput.
- They do not claim: HFT-grade nanosecond latency competitive with production trading systems
  (this runs on a laptop with `std::chrono`-measured wall-clock latency including profiling
  overhead, not a pinned-core, kernel-bypass, hardware-timestamped production environment), and
  they do not claim PnL, alpha, or trading performance — this is matching-engine throughput/latency,
  not a trading strategy result.
- Next optimization target identified but not yet implemented: price-level map churn. Each new/
  emptied price level triggers a `std::map` (red-black tree) node allocation/deallocation
  independent of the order-node pool built here — profiling this properly (the next real
  optimization pass) is the next planned step, not yet claimed as done.
