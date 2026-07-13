#pragma once

#include <cstdint>

namespace lob {

enum class Side : uint8_t { Buy = 0, Sell = 1 };

using OrderId = uint64_t;
// Fixed-point price in integer ticks (e.g. price * 1e8 for crypto), never a float —
// floating-point prices are a correctness bug waiting to happen in a matching engine.
using Price = int64_t;
using Qty = uint64_t;
// Monotonic arrival sequence number; used for time priority within a price level.
using Timestamp = uint64_t;

struct Order {
    OrderId id;
    Side side;
    Price price;
    Qty qty;
    Timestamp seq;
};

struct Fill {
    OrderId restingId;
    OrderId incomingId;
    Price price;
    Qty qty;
};

} // namespace lob
