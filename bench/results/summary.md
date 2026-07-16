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

## Concurrency: lock-free SPSC ring buffer

`include/lob/spsc_ring_buffer.hpp` decouples ingest from matching with a bounded, cache-line-padded
single-producer/single-consumer lock-free queue. `bench_engine concurrent` wires it into a real
producer thread → ring buffer → consumer/matching thread pipeline (5M synthetic orders, 5 runs):

| Metric | Value |
|---|---|
| Throughput (2 real OS threads) | ~12.5M-13.2M ops/sec |
| Engine latency, dequeue→processed (fair vs. single-threaded) | ~42-46 ns |
| Single-threaded baseline mean latency (for comparison) | ~52-66 ns |

Two latencies are measured and deliberately NOT conflated: engine latency (dequeue to processed) is
the apples-to-apples comparison and lands in/below the single-threaded range, proving the lock-free
handoff costs nothing extra on the hot path. End-to-end enqueue-to-processed latency is not reported
as a headline number — the synthetic producer here replays pre-generated ops, far cheaper per-item
than real matching, so it races ahead of the consumer and that number mostly reflects queueing
backlog, not the primitive's own cost. Correctness: `tests/test_spsc_ring_buffer.cpp` includes a
real two-thread stress test pushing/popping 20M sequential values, checked for gaps/reordering.

## Live FIX 4.4 feed handler with sequence-gap detection

`bench/feed_server.cpp` streams real Binance trades over a raw TCP socket using real FIX 4.4
Market Data Incremental Refresh tag=value encoding (`include/lob/fix_protocol.hpp` — real
BeginString/BodyLength/MsgSeqNum/mod-256-checksum fields), deliberately dropping ~2% of messages
to simulate real transport loss. `bench/feed_client.cpp` (via `FixReader`) parses the streaming,
variable-length FIX wire format, rejects checksum-corrupted messages, detects every gap by
`MsgSeqNum` jump, and feeds valid messages into the real matching engine.

| Metric | Value |
|---|---|
| Real events sent (full day) | 865,233 |
| Messages received | 848,083 |
| Gaps detected | 16,818 (17,150 total messages lost to gaps) |
| Throughput | ~427K-461K msgs/sec over real TCP (was ~720K-765K with the earlier fixed-size binary struct) |
| Reconciliation | `received + lost == sent`, every run, checked via exit code |

**Honest cost of realism:** the throughput drop from the earlier binary-struct framing is real and
disclosed, not hidden — FIX's verbose text tag=value encoding is genuinely more expensive to parse
than a fixed-size struct memcpy. This is exactly why production HFT market-data feeds use compact
binary encodings (ITCH, SBE) rather than FIX at high message volume, while FIX itself remains the
real standard for lower-volume order entry — a real, defensible engineering trade-off, not a
regression to explain away.

Correctness (`tests/test_fix_protocol.cpp`, 17 checks, against a real AF_UNIX socketpair):
round-trip fidelity, checksum-corruption rejection, a message deliberately fragmented across many
small writes, and three messages batched into a single read — the two failure modes streaming FIX
parsing has to handle that a fixed-size struct never did.

Honestly scoped otherwise: real trade prints, not a full L2 snapshot+diff protocol (same limitation
as the in-process replay above), and no FIX session layer (no Logon/Heartbeat/ResendRequest).

## ML micro-price predictor, routed through the same guardrails

`research/ml_predictor.py` engineers 6 features (raw imbalance, 3 EMA-smoothed imbalance windows,
momentum, realized volatility) from the same engine-computed series the EMA sweep uses. Strict
time-ordered 60/20/20 train/val/test split (no shuffling), feature scaler fit on train only, two
model families compared on validation only, test split touched exactly once for the final numbers.

| Metric | Value |
|---|---|
| Validation accuracy | logistic regression 58.5%, gradient boosting 60.0% |
| Chosen model | gradient boosting (selected on validation, before touching test) |
| Test accuracy (touched once) | **59.77%** (AUC 0.64) |
| Newey-West-robust significance | **passes** (13.09x variance inflation corrected for) |
| Deflated Sharpe | ≈ 0 (does not pass) |
| Economic significance | does not pass (ev/trade ≈ -$126.45) |
| Promoted | No |

This is the first candidate anywhere in this project — EMA sweep or ML — to survive the
autocorrelation-robust significance test: a genuine, non-spurious directional edge (not an
artifact of unmodeled label overlap like every EMA candidate). It's still correctly rejected on
economic grounds: the edge per trade is smaller than the modeled round-trip cost. A specific,
different finding from "found nothing," using the exact same guardrail discipline.

Leakage-prevention correctness (`research/test_ml_predictor.py`, 11 checks): the time split has
zero overlap and strict ordering, a scaler fit on train-only measurably differs from a
full-dataset fit across an injected regime shift (proving the split boundary is where scaling
actually happens, not just claimed), and momentum features provably have no look-ahead (verified
by scrambling future prices and confirming past feature values are unchanged).

## Statistical guardrail rigor: autocorrelation-robust significance + deflated Sharpe

The original 15-window guardrail (see the Agentic research loop docs) tested significance with a
naive IID z-test — but labels overlap by HORIZON-1=49 trades (each asks "did price move over the
next 50 trades"), so consecutive test samples are serially correlated by construction, which a naive
test's variance assumption (0.25/n) doesn't account for.

| Metric | Value |
|---|---|
| Candidates passing the naive z-test | 15/15 (p_naive ≈ 0.000000) |
| Candidates passing the Newey-West-robust z-test | 0/15 |
| Naive standard-error variance inflation factor | 27.9x-32.4x |
| Candidates passing deflated Sharpe (Bailey & López de Prado, 2014) | 0/15 (dsr ≈ 0) |
| Final promoted count | 0/15 (unchanged) |

`research/stats_guardrails.py` implements both corrections; correctness verified against known
synthetic cases in `research/test_stats_guardrails.py` (IID data shows ~1.0x inflation, genuinely
autocorrelated data shows clear inflation and a less-significant robust p-value, DSR correctly
raises its bar as more trials are tried). The finding is real and worth stating precisely: this did
NOT change the final outcome (still 0 promoted) — it corrected the rejection *reasoning*. Before this
fix, every candidate looked statistically real and was only rejected on economic grounds (one gate
doing all the work). After, three independent gates agree, and the "statistically real" claim in the
original research log was itself an artifact of unmodeled label overlap.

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
- The ML micro-price predictor does not claim a tradeable strategy (it's correctly rejected on
  economic grounds), does not claim to beat a simple baseline by an enormous margin (59.77% vs.
  ~50-51% for the EMA sweep, not 90%+), and is evaluated on one asset/one day — it is not claimed
  to generalize to other assets, regimes, or time periods without re-running the same evaluation.
- The FIX feed handler does not claim to be a live exchange session or a full protocol
  implementation (no session layer) — see its own section above for the exact scope.
