#pragma once

#include "types.hpp"

namespace lob {

// Intrusive doubly-linked-list node. Living inside a price level's list gives O(1)
// unlink for cancels without walking the list, and O(1) FIFO push for time priority.
struct OrderNode {
    Order order;
    OrderNode* prev = nullptr;
    OrderNode* next = nullptr;
};

} // namespace lob
