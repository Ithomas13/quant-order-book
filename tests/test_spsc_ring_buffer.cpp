// Correctness test for the lock-free SPSC ring buffer: single-threaded
// edge cases (empty/full/wrap-around), plus a real two-thread stress test
// that pushes/pops millions of sequential values and checks every value
// arrives exactly once, in order, with none dropped or duplicated -- the
// actual failure modes a broken lock-free queue produces under real
// concurrency, which a single-threaded test cannot catch.

#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <thread>

#include "lob/spsc_ring_buffer.hpp"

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

void test_empty_pop_fails() {
    SPSCRingBuffer<int> rb(8);
    int out;
    check(!rb.pop(out), "pop on empty buffer should fail");
}

void test_push_pop_order() {
    SPSCRingBuffer<int> rb(8);
    for (int i = 0; i < 5; ++i) check(rb.push(i), "push should succeed while under capacity");
    int out;
    for (int i = 0; i < 5; ++i) {
        check(rb.pop(out), "pop should succeed while items remain");
        check(out == i, "pop should return items in FIFO order");
    }
}

void test_full_push_fails() {
    // capacity rounds up to a power of two; one slot is always kept empty
    // to disambiguate full from empty, so an 8-capacity buffer holds 7.
    SPSCRingBuffer<int> rb(8);
    int pushed = 0;
    while (rb.push(pushed)) ++pushed;
    check(pushed == 7, "buffer of requested capacity 8 should hold exactly 7 items");
}

void test_wrap_around() {
    SPSCRingBuffer<int> rb(4); // holds 3
    int out;
    for (int round = 0; round < 100; ++round) {
        check(rb.push(round), "push should succeed after draining previous round");
        check(rb.pop(out), "pop should succeed immediately after push");
        check(out == round, "value should survive a full wrap-around cycle unchanged");
    }
}

// Two real threads: producer pushes 0..N-1 as fast as possible, consumer
// drains and verifies strict monotonic order with no gaps and no repeats.
// This is the test that actually exercises the atomics' memory ordering --
// a race in push()/pop() shows up here as an out-of-order or skipped value,
// not as a crash, which is why single-threaded tests alone aren't enough.
void test_concurrent_stress() {
    constexpr uint64_t kN = 20'000'000;
    SPSCRingBuffer<uint64_t> rb(1 << 16);

    std::thread producer([&]() {
        uint64_t i = 0;
        while (i < kN) {
            if (rb.push(i)) ++i;
        }
    });

    uint64_t expected = 0;
    uint64_t received = 0;
    bool orderOk = true;
    std::thread consumer([&]() {
        uint64_t val;
        while (received < kN) {
            if (rb.pop(val)) {
                if (val != expected) orderOk = false;
                ++expected;
                ++received;
            }
        }
    });

    producer.join();
    consumer.join();

    check(received == kN, "consumer should receive exactly as many items as producer sent");
    check(orderOk, "consumer should observe items in strict producer order with no gaps/dupes");
}

} // namespace

int main() {
    test_empty_pop_fails();
    test_push_pop_order();
    test_full_push_fails();
    test_wrap_around();
    test_concurrent_stress();

    std::printf("%d/%d checks passed\n", g_checks - g_failures, g_checks);
    if (g_failures > 0) {
        std::printf("%d FAILURES\n", g_failures);
        return 1;
    }
    std::printf("ALL TESTS PASSED\n");
    return 0;
}
