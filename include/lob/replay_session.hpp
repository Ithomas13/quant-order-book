#pragma once

// Shared "seed a resting book and keep it replenished" logic.
//
// Before this file, three different call sites reimplemented the same idea
// (seed N levels of two-sided liquidity around a mid price, top it up
// periodically so a long real-data replay doesn't drain a book that started
// with only a handful of resting orders) with three slightly different
// signatures: bench/bench_engine.cpp's runRealDataReplay, bench/feed_client.cpp's
// live-feed handler, and research/engine_backtest.py's Python-side replay.
// Only the C++ two are unified here; engine_backtest.py's replay function
// stays a genuinely separate implementation because it drives the book from
// Python through pybind11, not C++ directly, but it now consumes the same
// pipeline output this header's callers produce (see
// research/load_pipeline_output.py) rather than re-deriving imbalance itself.

#include <random>

#include "order_book.hpp"
#include "types.hpp"

namespace lob {

// Submits `levelsPerSide` resting buy and sell orders on each side of `mid`,
// spaced one tick apart, with quantity drawn uniformly from
// [minQty, maxQty]. Advances nextId/seq in place so repeated calls (e.g. from
// periodic replenishment during a long replay) never reissue an id or seq
// already used elsewhere in the same session.
template <typename Allocator>
void seedLiquidity(OrderBook<Allocator>& book, Price mid, OrderId& nextId, Timestamp& seq,
                    std::mt19937_64& rng, int levelsPerSide, Qty maxQty, Qty minQty = 100) {
    std::uniform_int_distribution<Qty> qtyDist(minQty, maxQty);
    for (int i = 1; i <= levelsPerSide; ++i) {
        book.submitLimit(nextId++, Side::Buy, mid - i, qtyDist(rng), seq++);
        book.submitLimit(nextId++, Side::Sell, mid + i, qtyDist(rng), seq++);
    }
}

// Bundles the id/seq counters and RNG a replay session needs so callers don't
// each hand-roll their own bookkeeping around seedLiquidity. Not an
// abstraction over the OrderBook itself -- callers still own and query the
// book directly -- just the small pile of mutable state every replay-style
// caller (real-data bench, live feed client) otherwise duplicates.
struct ReplaySession {
    OrderId nextId;
    Timestamp seq = 0;
    std::mt19937_64 rng;

    explicit ReplaySession(OrderId startId, uint64_t rngSeed) : nextId(startId), rng(rngSeed) {}

    template <typename Allocator>
    void seed(OrderBook<Allocator>& book, Price mid, int levelsPerSide, Qty maxQty, Qty minQty = 100) {
        seedLiquidity(book, mid, nextId, seq, rng, levelsPerSide, maxQty, minQty);
    }
};

} // namespace lob
