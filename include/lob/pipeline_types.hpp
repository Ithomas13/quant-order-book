#pragma once

// Shared type for the unified live pipeline (see bench/feed_client.cpp): the
// network/FIX-parse thread and the matching thread are two different
// threads, so a parsed trade has to cross the SPSCRingBuffer boundary
// carrying its own enqueue timestamp -- that's the only way the matching
// thread can later report a true queue-wait time (time spent sitting in the
// ring buffer) separate from engine time (time actually spent inside
// OrderBook::submitLimit), the same distinction bench_engine.cpp's
// synthetic-data "concurrent" mode already reports, now measured on live
// network+FIX-parsed data instead of a synthetic feed.

#include <chrono>

#include "fix_protocol.hpp"

namespace lob {

struct TimestampedTrade {
    FixTradeFields fix;
    std::chrono::steady_clock::time_point enqueuedAt;
};

} // namespace lob
