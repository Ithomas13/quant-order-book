#pragma once

#include <atomic>
#include <cstddef>
#include <vector>

namespace lob {

// Single-producer, single-consumer lock-free ring buffer. Fixed capacity
// (rounded up to a power of two), preallocated at construction so push/pop
// never allocate. Correctness relies on exactly one thread calling push()
// and exactly one (different) thread calling pop() -- this is not an
// MPSC/MPMC queue, and using it that way is a data race.
//
// Ordering: head_/tail_ are each written by only one thread and read by the
// other, so acquire/release on the cross-thread read is enough to publish
// the slot write (push) or the consumed slot (pop) without a full fence or
// a mutex. This is the standard bounded-SPSC pattern (see e.g. facebook/folly
// ProducerConsumerQueue), not a novel design -- the value here is applying
// it correctly and proving it under a real concurrent producer/consumer
// benchmark, not inventing a new lock-free algorithm.
template <typename T>
class SPSCRingBuffer {
public:
    explicit SPSCRingBuffer(std::size_t capacity)
        : capacity_(nextPow2(capacity)), mask_(capacity_ - 1), buffer_(capacity_) {}

    // Producer thread only.
    bool push(const T& item) {
        const std::size_t head = head_.load(std::memory_order_relaxed);
        const std::size_t nextHead = (head + 1) & mask_;
        if (nextHead == tail_.load(std::memory_order_acquire)) {
            return false; // full
        }
        buffer_[head] = item;
        head_.store(nextHead, std::memory_order_release);
        return true;
    }

    // Consumer thread only.
    bool pop(T& out) {
        const std::size_t tail = tail_.load(std::memory_order_relaxed);
        if (tail == head_.load(std::memory_order_acquire)) {
            return false; // empty
        }
        out = buffer_[tail];
        tail_.store((tail + 1) & mask_, std::memory_order_release);
        return true;
    }

    std::size_t capacity() const { return capacity_; }

private:
    static std::size_t nextPow2(std::size_t n) {
        std::size_t p = 1;
        while (p < n) p <<= 1;
        return p;
    }

    std::size_t capacity_;
    std::size_t mask_;
    std::vector<T> buffer_;
    // Padded to separate cache lines -- head_/tail_ are each hammered by a
    // different thread, so without padding they'd false-share one line and
    // every push/pop would ping-pong it between cores.
    alignas(64) std::atomic<std::size_t> head_{0};
    alignas(64) std::atomic<std::size_t> tail_{0};
};

} // namespace lob
