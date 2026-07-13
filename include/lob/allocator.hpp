#pragma once

#include <utility>
#include <vector>

#include "order_node.hpp"

namespace lob {

// Baseline allocator: one heap allocation/deallocation per order, via new/delete.
// This is the "naive" arm of the benchmark A/B.
class HeapNodeAllocator {
public:
    template <typename... Args>
    OrderNode* create(Args&&... args) {
        auto* n = new OrderNode();
        n->order = Order{std::forward<Args>(args)...};
        return n;
    }

    void destroy(OrderNode* n) { delete n; }

    // Kept for interface parity with PoolNodeAllocator so benchmark code is generic.
    static constexpr size_t overflowAllocs() { return 0; }
    static constexpr size_t capacity() { return 0; }
};

// Optimized allocator: preallocates a contiguous arena of nodes up front and hands
// out slots from a free list (a stack of reclaimed pointers). After warmup, order
// submit/cancel does zero calls into the system allocator on the arena's fast path.
// This is the direct optimization move: replace per-order malloc/free with a fixed
// pool and O(1) push/pop reuse, the same profile-then-fix motion used on STAPL.
class PoolNodeAllocator {
public:
    explicit PoolNodeAllocator(size_t capacity) : arena_(capacity) {
        freeList_.reserve(capacity);
        for (size_t i = 0; i < capacity; ++i) {
            freeList_.push_back(&arena_[i]);
        }
    }

    template <typename... Args>
    OrderNode* create(Args&&... args) {
        OrderNode* n;
        if (!freeList_.empty()) {
            n = freeList_.back();
            freeList_.pop_back();
        } else {
            // Arena exhausted: fall back to heap so the engine stays correct under
            // load spikes, but track it — this should read as ~0 in a sized benchmark.
            n = new OrderNode();
            ++overflowAllocs_;
        }
        n->order = Order{std::forward<Args>(args)...};
        n->prev = n->next = nullptr;
        return n;
    }

    void destroy(OrderNode* n) {
        if (n >= arena_.data() && n < arena_.data() + arena_.size()) {
            freeList_.push_back(n);
        } else {
            delete n;
        }
    }

    size_t overflowAllocs() const { return overflowAllocs_; }
    size_t capacity() const { return arena_.size(); }

private:
    std::vector<OrderNode> arena_;
    std::vector<OrderNode*> freeList_;
    size_t overflowAllocs_ = 0;
};

} // namespace lob
