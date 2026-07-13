#pragma once

#include "order_node.hpp"
#include "types.hpp"

namespace lob {

// FIFO queue of resting orders at a single price, implemented as an intrusive
// doubly-linked list so cancel-by-node is O(1) instead of an O(n) list scan.
class PriceLevel {
public:
    void pushBack(OrderNode* n) {
        n->prev = tail_;
        n->next = nullptr;
        if (tail_) {
            tail_->next = n;
        } else {
            head_ = n;
        }
        tail_ = n;
        ++count_;
        totalQty_ += n->order.qty;
    }

    void unlink(OrderNode* n) {
        if (n->prev) n->prev->next = n->next; else head_ = n->next;
        if (n->next) n->next->prev = n->prev; else tail_ = n->prev;
        n->prev = n->next = nullptr;
        --count_;
        totalQty_ -= n->order.qty;
    }

    void subQty(Qty delta) { totalQty_ -= delta; }

    OrderNode* front() const { return head_; }
    bool empty() const { return head_ == nullptr; }
    size_t count() const { return count_; }
    Qty totalQty() const { return totalQty_; }

private:
    OrderNode* head_ = nullptr;
    OrderNode* tail_ = nullptr;
    size_t count_ = 0;
    Qty totalQty_ = 0;
};

} // namespace lob
