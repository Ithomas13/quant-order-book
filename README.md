# Low-Latency C++ Order Book and Signal Evaluation Engine

A C++17 limit order book and matching engine with reproducible performance
benchmarks, concurrent ingestion, simplified FIX 4.4 parsing, Python bindings,
and statistically disciplined evaluation of short-horizon market signals.

## Highlights

| Area | Result |
|---|---|
| Matching engine | Price-time priority, O(1) cancellation, partial fills, quantity reduction, and multi-level sweeps |
| Correctness | 31 hand-worked order-book checks plus concurrent and protocol tests |
| Allocation optimization | 15-20% lower mean latency in controlled 5M-event A/B benchmarks |
| Historical replay | 865,233 BTCUSDT trade prints replayed against a seeded simulated resting book |
| Concurrency | SPSC producer/consumer pipeline validated with a 20M-value ordering stress test |
| Statistical finding | 15/15 EMA signals passed a naive IID test; 0/15 survived Newey-West correction |
| ML evaluation | 59.8% test accuracy and 0.64 AUC, rejected after deflated-Sharpe and cost checks |

## Architecture

```text
Historical BTCUSDT trade prints
              |
              v
      C++ matching engine
  price-time priority order book
              |
        pybind11 bindings
              |
              v
 Python feature / signal evaluation
              |
  Newey-West + deflated Sharpe
  + transaction-cost guardrails
```

Additional components:

- bounded SPSC ring buffer for producer/consumer ingestion
- simplified FIX 4.4 application-message encoder/parser over TCP
- optional LangGraph research workflow and MCP tool exposure
- FastAPI dashboard for committed and live benchmark results

## Matching Engine

The C++ core implements:

- strict price-time priority
- intrusive FIFO queues within each price level
- direct order-ID lookup for O(1) cancellation
- partial fills and multi-level sweeps
- in-place quantity reduction that preserves queue priority
- interchangeable heap and pooled allocators

Correctness is checked with hand-worked cases covering crossing,
non-crossing orders, partial fills, price priority, time priority,
cancellation, quantity reduction, and multi-level sweeps.

Key files:

- [`include/lob/order_book.hpp`](include/lob/order_book.hpp)
- [`include/lob/price_level.hpp`](include/lob/price_level.hpp)
- [`tests/test_order_book.cpp`](tests/test_order_book.cpp)

## Performance Work

The benchmark harness generates one deterministic 5M-event workload and runs
the same sequence against:

1. a heap-allocated implementation
2. an arena/free-list implementation

A second optimization pools internal container-node allocation used by the
price-level and order-location maps.

Observed on an Apple M4 Max development laptop with Apple Clang `-O3`:

| Metric | Heap allocation | Pooled allocation |
|---|---:|---:|
| Throughput | ~10.3M-13.2M ops/sec | ~12.5M-15.3M ops/sec |
| Mean latency | ~62-82 ns | ~52-66 ns |
| p99.9 latency | ~625-1041 ns | ~334-625 ns |

The pooled design reduced mean latency by roughly 15-20%. Exact figures vary
by approximately 10-15% with OS scheduling, thermal state, and background load.
The second optimization improved mean latency and throughput, including peak
pooled throughput from about 13.4M to 15.3M ops/sec, but did not produce a
uniform tail-latency improvement.

These are local development microbenchmarks using `std::chrono::steady_clock`,
not claims of production HFT latency.

Detailed benchmark notes and raw-result context are in
[`bench/results/summary.md`](bench/results/summary.md).

## Historical Trade Replay

The engine replays 865,233 Binance BTCUSDT aggregate trade prints from one day
as aggressor order flow against a seeded, periodically replenished simulated
resting book.

This measures how the engine handles historical price, quantity, side, and
arrival patterns. It does not reconstruct Binance's actual L2 or L3 order
book.

Observed replay throughput was approximately 14.1M-14.5M events/sec in the
local in-memory benchmark.

Key files:

- [`bench/csv_replay.hpp`](bench/csv_replay.hpp)
- [`bench/bench_engine.cpp`](bench/bench_engine.cpp)
- [`research/engine_backtest.py`](research/engine_backtest.py)

## Concurrent Ingestion

A bounded, cache-line-padded SPSC ring buffer decouples event ingestion from
matching using acquire/release atomics.

Correctness is validated by pushing and consuming 20M sequential values across
two threads and checking for gaps or reordering.

The concurrent benchmark separately reports:

- queue wait time
- dequeue-to-processed engine time
- total throughput

The reported ~42-46 ns engine metric is scoped to dequeue-to-processed matching
work. It is not end-to-end enqueue-to-processing latency, ring-buffer primitive
latency, or network-to-execution latency.

Key files:

- [`include/lob/spsc_ring_buffer.hpp`](include/lob/spsc_ring_buffer.hpp)
- [`tests/test_spsc_ring_buffer.cpp`](tests/test_spsc_ring_buffer.cpp)

## FIX 4.4 Parsing

The TCP feed path implements simplified FIX 4.4 Market Data Incremental Refresh
messages with:

- tag=value fields
- SOH delimiters
- BodyLength
- checksum verification
- sequence numbers
- fragmented socket reads
- multiple messages per read
- gap detection and reconciliation

It intentionally omits the FIX session layer, including Logon, Heartbeat, and
ResendRequest.

Key files:

- [`include/lob/fix_protocol.hpp`](include/lob/fix_protocol.hpp)
- [`bench/feed_server.cpp`](bench/feed_server.cpp)
- [`bench/feed_client.cpp`](bench/feed_client.cpp)
- [`tests/test_fix_protocol.cpp`](tests/test_fix_protocol.cpp)

## Signal Evaluation

The research layer reads top-of-book quantity imbalance from the C++ engine
through pybind11 and evaluates short-horizon direction signals.

A key finding was methodological:

- each label examines the next 50 trades
- adjacent labels therefore overlap and are serially correlated
- all 15 EMA variants appeared significant under a naive IID test
- Newey-West correction increased estimated variance by 28-32x
- 0 of 15 variants remained statistically significant
- deflated-Sharpe and transaction-cost checks also rejected all candidates

The project does not claim a profitable strategy.

Key files:

- [`research/stats_guardrails.py`](research/stats_guardrails.py)
- [`research/engine_backtest.py`](research/engine_backtest.py)
- [`research/test_stats_guardrails.py`](research/test_stats_guardrails.py)

## Machine Learning Experiment

A gradient-boosting classifier was trained on:

- raw and EMA-smoothed order-book imbalance
- short-term momentum
- realized volatility

Evaluation used:

- strict chronological 60/20/20 train/validation/test splits
- train-only feature scaling
- validation-only model selection
- one final test evaluation

Result:

- 59.8% test accuracy
- 0.64 ROC-AUC
- statistically significant under the Newey-West test
- rejected by deflated Sharpe and modeled transaction costs

The result is predictive in this narrow one-asset, one-day experiment, but not
economically tradeable under the project's cost assumptions.

Key files:

- [`research/ml_predictor.py`](research/ml_predictor.py)
- [`research/test_ml_predictor.py`](research/test_ml_predictor.py)

## Optional Agent Workflow

The repository also includes an optional research workflow around the same
engine and guardrails:

- LangGraph nodes for candidate proposal, backtesting, judging, and approval
- MCP tool exposure for the engine/backtester
- lightweight tracing for workflow timing
- a FastAPI dashboard for committed and live benchmark results

These components are secondary to the core systems project. They are useful for
exploring a human-reviewed research loop, but promotion decisions are still
gated by the deterministic statistical and economic checks.

Relevant files:

- [`research/signal_agent.py`](research/signal_agent.py)
- [`research/mcp_server.py`](research/mcp_server.py)
- [`research/tracing.py`](research/tracing.py)
- [`web/server.py`](web/server.py)

## Reproducing Results

```bash
make all
./scripts/fetch_data.sh
./scripts/run_benchmarks.sh

python3 -m venv research/.venv
research/.venv/bin/pip install -r research/requirements.txt -r python/requirements.txt
./python/build_ext.sh

research/.venv/bin/python research/test_stats_guardrails.py
research/.venv/bin/python research/test_ml_predictor.py
research/.venv/bin/python research/ml_predictor.py \
  --csv data/BTCUSDT-aggTrades-2026-07-10.csv

./build/bench_engine concurrent 5000000 42 0.3
```

For the full local CI path:

```bash
./scripts/ci.sh
```

## Scope and Limitations

- Benchmarks were run on a development laptop, not an isolated or pinned
  production benchmark host.
- Historical trade prints are replayed against simulated resting liquidity, not
  a reconstructed exchange book.
- The FIX implementation covers application messages and stream parsing, not
  the full session layer.
- The signal experiments use one asset and one day of data.
- The cost model is intentionally simple and does not model slippage, queue
  position, or maker rebates.
- No result should be interpreted as a profitable trading strategy.

## Repository Layout

```text
include/lob/   Matching engine, allocators, SPSC queue, FIX parsing
tests/         Correctness, concurrency, and protocol tests
bench/         Synthetic and historical replay benchmarks
python/        pybind11 bindings
research/      Signal evaluation, ML, statistical guardrails, optional agent workflow
web/           Local benchmark/results dashboard
scripts/       Build, data-fetch, CI, and reproduction scripts
```
