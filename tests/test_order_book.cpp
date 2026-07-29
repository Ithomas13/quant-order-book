// Correctness test suite for the order book / matching engine.
// Deliberately dependency-free (no gtest/Catch2) so the whole project builds
// with nothing but a C++17 compiler. Each test is a small, hand-worked case
// with a manually computed expected result — these are the cases the
// benchmark numbers are trusted on top of.

#include <cstdio>
#include <cstdlib>
#include <string>

#include "lob/allocator.hpp"
#include "lob/order_book.hpp"

using namespace lob;

namespace {

int g_failures = 0;
int g_checks = 0;

void check(bool cond, const std::string& msg) {
    ++g_checks;
    if (!cond) {
        ++g_failures;
        std::fprintf(stderr, "FAIL: %s\n", msg.c_str());
    }
}

template <typename T>
void checkEq(const T& actual, const T& expected, const std::string& msg) {
    ++g_checks;
    if (!(actual == expected)) {
        ++g_failures;
        std::fprintf(stderr, "FAIL: %s (expected %lld, got %lld)\n", msg.c_str(),
                      static_cast<long long>(expected), static_cast<long long>(actual));
    }
}

using Book = OrderBook<HeapNodeAllocator>;

Book makeBook() { return Book(HeapNodeAllocator{}); }

// A resting sell at 100 crosses a buy at 100 -> full fill, one trade.
void test_simple_cross() {
    Book book = makeBook();
    auto fills1 = book.submitLimit(1, Side::Sell, 100, 10, 1);
    check(fills1.empty(), "resting sell should not generate fills on entry");

    auto fills2 = book.submitLimit(2, Side::Buy, 100, 10, 2);
    checkEq<size_t>(fills2.size(), 1, "one fill expected on exact cross");
    if (!fills2.empty()) {
        checkEq<Price>(fills2[0].price, 100, "fill price should be the resting order's price");
        checkEq<Qty>(fills2[0].qty, 10, "fill qty should be the full matched size");
        checkEq<OrderId>(fills2[0].restingId, 1, "resting id should be the sell order");
        checkEq<OrderId>(fills2[0].incomingId, 2, "incoming id should be the buy order");
    }
    check(!book.hasBid() && !book.hasAsk(), "book should be empty after full cross");
}

// Incoming order larger than the resting order: partial fill, remainder rests.
void test_partial_fill_rests() {
    Book book = makeBook();
    book.submitLimit(1, Side::Sell, 100, 5, 1);
    auto fills = book.submitLimit(2, Side::Buy, 100, 12, 2);

    checkEq<size_t>(fills.size(), 1, "partial fill still produces exactly one trade here");
    checkEq<Qty>(fills[0].qty, 5, "trade should be capped at the resting order's size");
    check(!book.hasAsk(), "resting ask should be fully consumed");
    check(book.hasBid(), "remaining 7 units of the buy order should rest");
    checkEq<Qty>(book.bestBidQty(), 7, "resting buy qty should be incoming minus matched");
}

// Two sells at the same price: earlier order (lower seq) must fill first (time priority).
void test_time_priority_fifo() {
    Book book = makeBook();
    book.submitLimit(1, Side::Sell, 100, 5, 1); // arrives first
    book.submitLimit(2, Side::Sell, 100, 5, 2); // arrives second, same price

    auto fills = book.submitLimit(3, Side::Buy, 100, 5, 3);
    checkEq<size_t>(fills.size(), 1, "should match exactly one resting order");
    checkEq<OrderId>(fills[0].restingId, 1, "earlier-arrived order at the same price must fill first");
}

// A better-priced sell must fill before a worse-priced one, even if it arrived later (price priority).
void test_price_priority() {
    Book book = makeBook();
    book.submitLimit(1, Side::Sell, 101, 5, 1); // worse price, arrives first
    book.submitLimit(2, Side::Sell, 100, 5, 2); // better price for the buyer, arrives second

    auto fills = book.submitLimit(3, Side::Buy, 101, 5, 3);
    checkEq<size_t>(fills.size(), 1, "should match exactly one resting order");
    checkEq<OrderId>(fills[0].restingId, 2, "better price must fill first, ahead of arrival order");
    checkEq<Price>(fills[0].price, 100, "trade should print at the resting (better) price");
}

// A buy that doesn't cross any resting ask rests without generating a fill.
void test_no_cross_rests() {
    Book book = makeBook();
    book.submitLimit(1, Side::Sell, 105, 10, 1);
    auto fills = book.submitLimit(2, Side::Buy, 100, 10, 2);
    check(fills.empty(), "a buy below the best ask should not cross");
    check(book.hasBid() && book.hasAsk(), "both orders should remain resting");
}

// Cancel must remove a resting order so it can no longer match, without touching others at the level.
void test_cancel_then_no_match() {
    Book book = makeBook();
    book.submitLimit(1, Side::Sell, 100, 5, 1);
    book.submitLimit(2, Side::Sell, 100, 5, 2);
    bool cancelled = book.cancel(1);
    check(cancelled, "cancel should succeed for a resting order");

    auto fills = book.submitLimit(3, Side::Buy, 100, 5, 3);
    checkEq<size_t>(fills.size(), 1, "only the non-cancelled order should be eligible to match");
    checkEq<OrderId>(fills[0].restingId, 2, "the cancelled order (id 1) must never fill");

    bool cancelAgain = book.cancel(1);
    check(!cancelAgain, "cancelling an already-cancelled/filled id must fail cleanly");
}

// A multi-level sweep: incoming buy walks through two ask price levels.
void test_multi_level_sweep() {
    Book book = makeBook();
    book.submitLimit(1, Side::Sell, 100, 5, 1);
    book.submitLimit(2, Side::Sell, 101, 5, 2);

    auto fills = book.submitLimit(3, Side::Buy, 101, 10, 3);
    checkEq<size_t>(fills.size(), 2, "sweep should generate a fill at each level it walks through");
    checkEq<Price>(fills[0].price, 100, "sweep must consume the best (lowest ask) level first");
    checkEq<Price>(fills[1].price, 101, "sweep should then consume the next level up");
    check(!book.hasAsk(), "both ask levels should be fully consumed");
}

// reduceQty should shrink a resting order's size while keeping the rest of the queue intact.
void test_reduce_qty() {
    Book book = makeBook();
    book.submitLimit(1, Side::Sell, 100, 10, 1);
    bool ok = book.reduceQty(1, 4);
    check(ok, "reduceQty should succeed for a valid shrink");
    checkEq<Qty>(book.bestAskQty(), 4, "level total qty should reflect the reduced size");

    auto fills = book.submitLimit(2, Side::Buy, 100, 4, 2);
    checkEq<size_t>(fills.size(), 1, "reduced order should still be fully matchable at its new size");
    checkEq<Qty>(fills[0].qty, 4, "fill should reflect the reduced quantity, not the original");
}

// Duplicate order IDs must be rejected before they can overwrite the location map.
void test_duplicate_order_id_is_rejected() {
    Book book = makeBook();
    book.submitLimit(1, Side::Sell, 100, 5, 1);

    auto fills = book.submitLimit(1, Side::Sell, 101, 7, 2);
    check(fills.empty(), "duplicate id submit should not generate fills");
    checkEq<size_t>(book.orderCount(), 1, "duplicate id submit should not add a second resting order");
    checkEq<Price>(book.bestAsk(), 100, "original order price should remain authoritative");
    checkEq<Qty>(book.bestAskQty(), 5, "original order qty should remain authoritative");

    check(book.cancel(1), "original order should remain cancellable after duplicate submit");
    check(!book.hasAsk(), "duplicate submit must not leave uncancellable ghost liquidity");
    check(!book.hasOrder(1), "cancel should remove the original id from the location map");
}

void test_invalid_order_inputs_are_rejected() {
    Book book = makeBook();

    auto zeroQty = book.submitLimit(1, Side::Sell, 100, 0, 1);
    check(zeroQty.empty(), "zero-quantity order should not generate fills");
    check(!book.hasOrder(1), "zero-quantity order should not enter the location map");
    check(!book.hasAsk(), "zero-quantity sell should not create an ask level");

    auto zeroPrice = book.submitLimit(2, Side::Buy, 0, 10, 2);
    check(zeroPrice.empty(), "zero-price order should not generate fills");
    check(!book.hasOrder(2), "zero-price order should not enter the location map");
    check(!book.hasBid(), "zero-price buy should not create a bid level");

    auto negativePrice = book.submitLimit(3, Side::Sell, -1, 10, 3);
    check(negativePrice.empty(), "negative-price order should not generate fills");
    check(!book.hasOrder(3), "negative-price order should not enter the location map");
    check(!book.hasAsk(), "negative-price sell should not create an ask level");
}

} // namespace

int main() {
    test_simple_cross();
    test_partial_fill_rests();
    test_time_priority_fifo();
    test_price_priority();
    test_no_cross_rests();
    test_cancel_then_no_match();
    test_multi_level_sweep();
    test_reduce_qty();
    test_duplicate_order_id_is_rejected();
    test_invalid_order_inputs_are_rejected();

    std::printf("%d/%d checks passed\n", g_checks - g_failures, g_checks);
    if (g_failures > 0) {
        std::printf("%d FAILURES\n", g_failures);
        return 1;
    }
    std::printf("ALL TESTS PASSED\n");
    return 0;
}
