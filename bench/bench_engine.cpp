// Benchmark harness for the order book / matching engine.
//
// Two modes:
//   synth <N> [seed] [cancelRatio]
//       Deterministic synthetic order flow, run once with HeapNodeAllocator
//       (naive, one new/delete per order) and once with PoolNodeAllocator
//       (arena free-list) against the IDENTICAL generated event sequence.
//       This is the controlled A/B behind the optimization bullet: one
//       variable changed (the allocator), everything else held fixed.
//
//   real <csv-path> [limit]
//       Replays real Binance aggTrades as order submissions against a
//       seeded resting book (see bench/csv_replay.hpp for the exact,
//       honestly-documented methodology). Produces the "processed N real
//       market events" scale number and latency stats on real-world input.
//
// Every number this prints is reproducible by re-running the binary — that
// reproducibility is the whole point (see the project plan's truthfulness
// guardrails: no number goes on a resume that can't be regenerated on demand).

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <random>
#include <string>
#include <vector>

#include "csv_replay.hpp"
#include "lob/allocator.hpp"
#include "lob/order_book.hpp"

using namespace lob;
using Clock = std::chrono::steady_clock;

namespace {

struct LatencyStats {
    double meanNs = 0;
    uint64_t p50Ns = 0;
    uint64_t p90Ns = 0;
    uint64_t p99Ns = 0;
    uint64_t p999Ns = 0;
    uint64_t maxNs = 0;
};

LatencyStats computeStats(std::vector<uint64_t> latencies) {
    LatencyStats stats;
    if (latencies.empty()) return stats;
    std::sort(latencies.begin(), latencies.end());
    auto pct = [&](double p) -> uint64_t {
        size_t idx = static_cast<size_t>(p / 100.0 * (latencies.size() - 1));
        return latencies[idx];
    };
    double sum = 0;
    for (auto v : latencies) sum += static_cast<double>(v);
    stats.meanNs = sum / static_cast<double>(latencies.size());
    stats.p50Ns = pct(50.0);
    stats.p90Ns = pct(90.0);
    stats.p99Ns = pct(99.0);
    stats.p999Ns = pct(99.9);
    stats.maxNs = latencies.back();
    return stats;
}

enum class OpKind { Submit, Cancel };

struct BenchOp {
    OpKind kind;
    OrderId id;       // for Submit: the new order's id. For Cancel: the target id.
    Side side;
    Price price;
    Qty qty;
    Timestamp seq;
};

// Deterministic synthetic order-flow generator: a random-walking mid price,
// a mix of marketable (crossing) and resting limit orders, and a cancel
// stream sampled from previously-resting order ids. Pregenerated (not
// interleaved with the timed loop) so RNG cost is never measured as engine cost.
std::vector<BenchOp> genSyntheticOps(size_t numOrders, uint64_t seed, double cancelRatio) {
    std::mt19937_64 rng(seed);
    std::uniform_real_distribution<double> unit(0.0, 1.0);
    std::uniform_int_distribution<int64_t> walk(-5, 5);
    std::uniform_int_distribution<Qty> qtyDist(1, 500);

    std::vector<BenchOp> ops;
    ops.reserve(static_cast<size_t>(numOrders * (1.0 + cancelRatio)));

    Price mid = 1'000'000; // arbitrary starting tick price
    std::vector<OrderId> restingIds;
    restingIds.reserve(numOrders);

    OrderId nextId = 1;
    Timestamp seq = 0;

    for (size_t i = 0; i < numOrders; ++i) {
        mid += walk(rng);
        Side side = (unit(rng) < 0.5) ? Side::Buy : Side::Sell;
        Qty qty = qtyDist(rng);
        bool crosses = unit(rng) < 0.3; // ~30% of flow is marketable

        Price price;
        if (crosses) {
            price = (side == Side::Buy) ? mid + 50 : mid - 50; // guaranteed to cross resting depth near mid
        } else {
            int64_t spread = 1 + static_cast<int64_t>(unit(rng) * 20);
            price = (side == Side::Buy) ? mid - spread : mid + spread;
        }

        OrderId id = nextId++;
        ops.push_back(BenchOp{OpKind::Submit, id, side, price, qty, seq++});
        if (!crosses) restingIds.push_back(id);

        if (!restingIds.empty() && unit(rng) < cancelRatio) {
            std::uniform_int_distribution<size_t> pick(0, restingIds.size() - 1);
            OrderId target = restingIds[pick(rng)];
            ops.push_back(BenchOp{OpKind::Cancel, target, side, 0, 0, seq++});
        }
    }
    return ops;
}

template <typename Allocator>
size_t allocOverflow(OrderBook<Allocator>& book) {
    return book.allocator().overflowAllocs();
}

template <typename Allocator>
void runSynthetic(const std::string& label, Allocator allocInstance, const std::vector<BenchOp>& ops) {
    OrderBook<Allocator> book(std::move(allocInstance));
    std::vector<uint64_t> latencies;
    latencies.reserve(ops.size());

    auto wallStart = Clock::now();
    for (const auto& op : ops) {
        auto t0 = Clock::now();
        if (op.kind == OpKind::Submit) {
            book.submitLimit(op.id, op.side, op.price, op.qty, op.seq);
        } else {
            book.cancel(op.id);
        }
        auto t1 = Clock::now();
        latencies.push_back(static_cast<uint64_t>(
            std::chrono::duration_cast<std::chrono::nanoseconds>(t1 - t0).count()));
    }
    auto wallEnd = Clock::now();

    double wallSec = std::chrono::duration<double>(wallEnd - wallStart).count();
    double throughput = static_cast<double>(ops.size()) / wallSec;
    LatencyStats stats = computeStats(latencies);

    std::printf("---- %s ----\n", label.c_str());
    std::printf("ops:              %zu (submits + cancels)\n", ops.size());
    std::printf("wall time:        %.4f s\n", wallSec);
    std::printf("throughput:       %.0f ops/sec\n", throughput);
    std::printf("latency mean:     %.1f ns\n", stats.meanNs);
    std::printf("latency p50:      %llu ns\n", (unsigned long long)stats.p50Ns);
    std::printf("latency p90:      %llu ns\n", (unsigned long long)stats.p90Ns);
    std::printf("latency p99:      %llu ns\n", (unsigned long long)stats.p99Ns);
    std::printf("latency p99.9:    %llu ns\n", (unsigned long long)stats.p999Ns);
    std::printf("latency max:      %llu ns\n", (unsigned long long)stats.maxNs);
    std::printf("final book state: %zu resting orders, %zu bid levels, %zu ask levels\n",
                book.orderCount(), book.bidLevels(), book.askLevels());
    std::printf("allocator overflow allocs: %zu\n\n", allocOverflow(book));
}

void runSyntheticBenchmark(size_t numOrders, uint64_t seed, double cancelRatio) {
    auto ops = genSyntheticOps(numOrders, seed, cancelRatio);
    std::printf("Generated %zu synthetic events (seed=%llu, cancelRatio=%.2f)\n\n", ops.size(),
                (unsigned long long)seed, cancelRatio);

    runSynthetic("NAIVE (HeapNodeAllocator: new/delete per order)", HeapNodeAllocator{}, ops);
    runSynthetic("OPTIMIZED (PoolNodeAllocator: preallocated arena free-list)",
                 PoolNodeAllocator(numOrders + 1024), ops);
}

// Seeds a resting book with synthetic two-sided liquidity around `mid`, and
// (called periodically during replay) replenishes it so 865k+ sequential real
// trades don't drain a book that starts with only a handful of resting orders.
template <typename Allocator>
void seedLiquidity(OrderBook<Allocator>& book, Price mid, OrderId& nextId, Timestamp& seq,
                    std::mt19937_64& rng, int levelsPerSide, Qty maxQty) {
    std::uniform_int_distribution<Qty> qtyDist(100, maxQty);
    for (int i = 1; i <= levelsPerSide; ++i) {
        book.submitLimit(nextId++, Side::Buy, mid - i, qtyDist(rng), seq++);
        book.submitLimit(nextId++, Side::Sell, mid + i, qtyDist(rng), seq++);
    }
}

void runRealDataReplay(const std::string& csvPath, size_t limit) {
    auto events = bench::loadAggTrades(csvPath, limit);
    if (events.empty()) {
        std::fprintf(stderr, "No events loaded from %s (bad path or empty file)\n", csvPath.c_str());
        return;
    }
    std::printf("Loaded %zu real trade events from %s\n\n", events.size(), csvPath.c_str());

    PoolNodeAllocator alloc(20'000);
    OrderBook<PoolNodeAllocator> book(std::move(alloc));

    std::mt19937_64 rng(1234567);
    OrderId nextId = 1'000'000'000; // separate id space from replayed trade ids, never collides
    Timestamp seq = 0;

    seedLiquidity(book, events.front().price, nextId, seq, rng, /*levelsPerSide=*/2000, /*maxQty=*/50'000);

    std::vector<uint64_t> latencies;
    latencies.reserve(events.size());
    size_t matched = 0;

    auto wallStart = Clock::now();
    for (size_t i = 0; i < events.size(); ++i) {
        const auto& ev = events[i];
        auto t0 = Clock::now();
        auto fills = book.submitLimit(nextId++, ev.aggressorSide, ev.price, ev.qty, seq++);
        auto t1 = Clock::now();
        latencies.push_back(static_cast<uint64_t>(
            std::chrono::duration_cast<std::chrono::nanoseconds>(t1 - t0).count()));
        if (!fills.empty()) ++matched;

        // Replenish liquidity periodically near the current top of book so a
        // single day's real trade tape doesn't run the seeded book dry.
        if (i % 2000 == 0 && book.hasBid() && book.hasAsk()) {
            Price replenishMid = (book.bestBid() + book.bestAsk()) / 2;
            seedLiquidity(book, replenishMid, nextId, seq, rng, /*levelsPerSide=*/50, /*maxQty=*/20'000);
        }
    }
    auto wallEnd = Clock::now();

    double wallSec = std::chrono::duration<double>(wallEnd - wallStart).count();
    LatencyStats stats = computeStats(latencies);

    std::printf("---- REAL DATA REPLAY (Binance aggTrades) ----\n");
    std::printf("real events replayed: %zu\n", events.size());
    std::printf("matched top-of-book:  %zu (%.1f%%)\n", matched,
                100.0 * static_cast<double>(matched) / static_cast<double>(events.size()));
    std::printf("wall time:            %.4f s\n", wallSec);
    std::printf("throughput:           %.0f orders/sec\n",
                static_cast<double>(events.size()) / wallSec);
    std::printf("latency mean:         %.1f ns\n", stats.meanNs);
    std::printf("latency p50:          %llu ns\n", (unsigned long long)stats.p50Ns);
    std::printf("latency p99:          %llu ns\n", (unsigned long long)stats.p99Ns);
    std::printf("latency max:          %llu ns\n", (unsigned long long)stats.maxNs);
    std::printf("final book state:     %zu resting orders\n\n", book.orderCount());
}

} // namespace

int main(int argc, char** argv) {
    std::string mode = (argc > 1) ? argv[1] : "synth";

    if (mode == "synth") {
        size_t numOrders = (argc > 2) ? std::stoull(argv[2]) : 1'000'000;
        uint64_t seed = (argc > 3) ? std::stoull(argv[3]) : 42;
        double cancelRatio = (argc > 4) ? std::stod(argv[4]) : 0.3;
        runSyntheticBenchmark(numOrders, seed, cancelRatio);
    } else if (mode == "real") {
        if (argc < 3) {
            std::fprintf(stderr, "usage: %s real <csv-path> [limit]\n", argv[0]);
            return 1;
        }
        size_t limit = (argc > 3) ? std::stoull(argv[3]) : 0;
        runRealDataReplay(argv[2], limit);
    } else {
        std::fprintf(stderr, "usage: %s [synth <N> [seed] [cancelRatio] | real <csv-path> [limit]]\n",
                      argv[0]);
        return 1;
    }
    return 0;
}
