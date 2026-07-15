#pragma once

#include <cstddef>
#include <vector>

namespace lob {

// A minimal STL allocator that recycles fixed-size blocks via a per-type
// free list. Node-based containers (std::map, std::unordered_map) allocate
// exactly one internal node object per element, so a per-type free list
// eliminates the malloc/free round trip on steady-state insert/erase churn.
//
// This is the second optimization pass on this engine: allocator.hpp's
// PoolNodeAllocator pooled ORDER nodes; this pools the PRICE-LEVEL MAP's
// own internal tree/bucket nodes, which the first pass explicitly did not
// touch (see bench/results/summary.md's "next optimization target" note).
// Same idea, applied one layer down.
//
// Deliberately simple: single-threaded (this engine is single-threaded),
// process-lifetime free list (never shrinks back to the OS), one static
// free list shared by every rebound/copied instance of PoolSTLAllocator<T>
// — necessary because std::map/std::unordered_map copy their allocator
// internally, and a per-instance free list would fragment across copies
// instead of actually reusing memory across them.
template <typename T>
class PoolSTLAllocator {
public:
    using value_type = T;

    PoolSTLAllocator() noexcept = default;
    template <typename U>
    PoolSTLAllocator(const PoolSTLAllocator<U>&) noexcept {}

    T* allocate(std::size_t n) {
        if (n == 1) {
            auto& freeList = pool();
            if (!freeList.empty()) {
                T* p = freeList.back();
                freeList.pop_back();
                return p;
            }
        }
        return static_cast<T*>(::operator new(n * sizeof(T)));
    }

    void deallocate(T* p, std::size_t n) noexcept {
        if (n == 1) {
            pool().push_back(p);
            return;
        }
        ::operator delete(p);
    }

    template <typename U>
    bool operator==(const PoolSTLAllocator<U>&) const noexcept { return true; }
    template <typename U>
    bool operator!=(const PoolSTLAllocator<U>&) const noexcept { return false; }

    // Pre-sizes the free list's own backing storage so it doesn't reallocate
    // mid-run — without this, the pool still avoids node malloc/free, but the
    // vector<T*> tracking free slots can itself grow and copy under load,
    // showing up as an occasional tail-latency spike that has nothing to do
    // with order processing. Safe to call repeatedly (a no-op once capacity
    // is already sufficient) and safe to call from multiple OrderBook
    // instances sharing this pool.
    static void reserve(std::size_t n) { pool().reserve(n); }

private:
    // Function-local static: one free list per instantiated T, shared by
    // every PoolSTLAllocator<T> in the process regardless of which
    // container or copy created it.
    static std::vector<T*>& pool() {
        static std::vector<T*> freeList;
        return freeList;
    }
};

} // namespace lob
