#pragma once

#include <algorithm>
#include <cassert>
#include <functional>
#include <map>
#include <unordered_map>
#include <vector>

#include "map_allocator.hpp"
#include "price_level.hpp"
#include "types.hpp"

namespace lob {

struct OrderLocation {
    Side side;
    Price price;
    OrderNode* node;
};

// Limit order book + matching engine with strict price-time priority.
//
// Templated on the node allocator so the same matching logic backs both the
// naive benchmark arm (HeapNodeAllocator) and the optimized arm
// (PoolNodeAllocator) — the optimization is a swapped allocator, not a
// rewritten engine, which is what keeps the before/after comparison honest.
template <typename Allocator>
class OrderBook {
public:
    explicit OrderBook(Allocator alloc) : alloc_(std::move(alloc)) {
        // See map_allocator.hpp:reserve — avoids a mid-run vector-growth
        // latency spike in the price-level/location pools. Cheap and
        // idempotent; harmless to call from every OrderBook instance.
        PoolSTLAllocator<LevelPair>::reserve(8192);
        PoolSTLAllocator<LocationPair>::reserve(1'048'576);
    }

    // Matches the incoming order against the opposite side (price-time priority),
    // then rests any unfilled remainder in the book. Returns the fills generated.
    std::vector<Fill> submitLimit(OrderId id, Side side, Price price, Qty qty, Timestamp seq) {
        std::vector<Fill> fills;
        if (price <= 0 || qty == 0) {
            return fills;
        }
        if (locations_.find(id) != locations_.end()) {
            return fills;
        }

        Qty remaining = qty;

        if (side == Side::Buy) {
            matchAgainst(asks_, id, price, remaining, fills,
                         [](Price restingPx, Price incomingPx) { return restingPx <= incomingPx; });
        } else {
            matchAgainst(bids_, id, price, remaining, fills,
                         [](Price restingPx, Price incomingPx) { return restingPx >= incomingPx; });
        }

        if (remaining > 0) {
            rest(id, side, price, remaining, seq);
        }
        return fills;
    }

    bool cancel(OrderId id) {
        auto it = locations_.find(id);
        if (it == locations_.end()) return false;
        const OrderLocation loc = it->second;
        if (loc.side == Side::Buy) {
            eraseFromBook(bids_, loc);
        } else {
            eraseFromBook(asks_, loc);
        }
        locations_.erase(it);
        return true;
    }

    // Reduces a resting order's quantity in place, preserving time priority —
    // matches real exchange semantics (a size-only reduction keeps queue position;
    // increasing size or moving price requires cancel + resubmit, which loses it).
    bool reduceQty(OrderId id, Qty newQty) {
        auto it = locations_.find(id);
        if (it == locations_.end()) return false;
        if (newQty == 0) return cancel(id);
        const OrderLocation& loc = it->second;
        Qty oldQty = loc.node->order.qty;
        if (newQty >= oldQty) return false;
        if (loc.side == Side::Buy) {
            bids_.find(loc.price)->second.subQty(oldQty - newQty);
        } else {
            asks_.find(loc.price)->second.subQty(oldQty - newQty);
        }
        loc.node->order.qty = newQty;
        return true;
    }

    bool hasBid() const { return !bids_.empty(); }
    bool hasAsk() const { return !asks_.empty(); }
    Price bestBid() const { return bids_.begin()->first; }
    Price bestAsk() const { return asks_.begin()->first; }
    Qty bestBidQty() const { return bids_.begin()->second.totalQty(); }
    Qty bestAskQty() const { return asks_.begin()->second.totalQty(); }
    size_t orderCount() const { return locations_.size(); }
    size_t bidLevels() const { return bids_.size(); }
    size_t askLevels() const { return asks_.size(); }
    bool hasOrder(OrderId id) const { return locations_.find(id) != locations_.end(); }

    Allocator& allocator() { return alloc_; }
    const Allocator& allocator() const { return alloc_; }

private:
    template <typename Book, typename Crosses>
    void matchAgainst(Book& opposite, OrderId incomingId, Price incomingPx, Qty& remaining,
                       std::vector<Fill>& fills, Crosses crosses) {
        while (remaining > 0 && !opposite.empty()) {
            auto lvlIt = opposite.begin();
            Price restingPx = lvlIt->first;
            if (!crosses(restingPx, incomingPx)) break;

            PriceLevel& level = lvlIt->second;
            while (remaining > 0 && !level.empty()) {
                OrderNode* resting = level.front();
                Qty tradeQty = std::min(remaining, resting->order.qty);

                fills.push_back(Fill{resting->order.id, incomingId, restingPx, tradeQty});
                remaining -= tradeQty;
                resting->order.qty -= tradeQty;
                level.subQty(tradeQty);

                if (resting->order.qty == 0) {
                    OrderId restingId = resting->order.id;
                    level.unlink(resting);
                    locations_.erase(restingId);
                    alloc_.destroy(resting);
                }
            }
            if (level.empty()) opposite.erase(lvlIt);
        }
    }

    void rest(OrderId id, Side side, Price price, Qty qty, Timestamp seq) {
        OrderNode* node = alloc_.create(id, side, price, qty, seq);
        if (side == Side::Buy) {
            bids_[price].pushBack(node);
        } else {
            asks_[price].pushBack(node);
        }
        locations_[id] = OrderLocation{side, price, node};
    }

    template <typename Book>
    void eraseFromBook(Book& book, const OrderLocation& loc) {
        auto lvlIt = book.find(loc.price);
        assert(lvlIt != book.end());
        lvlIt->second.unlink(loc.node);
        alloc_.destroy(loc.node);
        if (lvlIt->second.empty()) book.erase(lvlIt);
    }

    using LevelPair = std::pair<const Price, PriceLevel>;
    using LocationPair = std::pair<const OrderId, OrderLocation>;

    // bids_ and asks_ intentionally share PoolSTLAllocator<LevelPair> — same
    // element type means the same internal tree-node layout, so a node freed
    // from one side is immediately reusable by the other rather than each
    // side hoarding its own excess capacity.
    std::map<Price, PriceLevel, std::greater<Price>, PoolSTLAllocator<LevelPair>> bids_;
    std::map<Price, PriceLevel, std::less<Price>, PoolSTLAllocator<LevelPair>> asks_;
    std::unordered_map<OrderId, OrderLocation, std::hash<OrderId>, std::equal_to<OrderId>,
                        PoolSTLAllocator<LocationPair>> locations_;
    Allocator alloc_;
};

} // namespace lob
