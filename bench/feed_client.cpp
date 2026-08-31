// The unified live simulation pipeline: this is the one binary in the repo
// that actually exercises all three subsystems -- FIX parsing, the SPSC
// ring buffer, and the matching engine -- as a single connected pipeline,
// instead of each being demoed in isolation (bench_engine.cpp's `concurrent`
// mode drives the SPSC ring buffer with synthetic data and no FIX/network at
// all; `real` mode drives the engine directly from a CSV with no
// concurrency; this file used to do the same thing, parsing FIX and calling
// book.submitLimit() back-to-back on one thread with the ring buffer never
// in the path).
//
// Two threads:
//   network thread  -- connects to feed_server, runs FixReader (see
//                       lob/fix_protocol.hpp) over the live TCP socket,
//                       detects sequence gaps and checksum failures, and
//                       pushes each successfully parsed trade onto a
//                       lob::SPSCRingBuffer<TimestampedTrade>.
//   matching thread -- pops off the ring buffer and applies each trade to
//                       the real OrderBook via submitLimit, the same call
//                       every other benchmark mode uses. Reports two
//                       latencies exactly like bench_engine.cpp's synthetic
//                       `concurrent` mode: queue-wait (parsed-but-not-yet-
//                       matched backlog) and engine time (dequeue to
//                       processed), so the live-data number is directly
//                       comparable to the synthetic-data one.
//
// The matching thread also appends one JSONL record per processed trade
// (pre-trade top-of-book quantity imbalance, price, side, whether it
// matched) to an optional output file. That JSONL is what
// research/load_pipeline_output.py reads -- the Python research layer now
// consumes the output of this real network+FIX+SPSC+matching pipeline
// instead of re-deriving imbalance with its own separate CSV replay.
//
// usage: feed_client <host> <port> <expectedEventCount> [jsonlOutPath]

#include <algorithm>
#include <arpa/inet.h>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <netinet/in.h>
#include <string>
#include <sys/socket.h>
#include <thread>
#include <unistd.h>
#include <vector>

#include "lob/allocator.hpp"
#include "lob/fix_protocol.hpp"
#include "lob/order_book.hpp"
#include "lob/pipeline_types.hpp"
#include "lob/replay_session.hpp"
#include "lob/spsc_ring_buffer.hpp"

using namespace lob;
using Clock = std::chrono::steady_clock;

namespace {

struct LatencyStats {
    double meanNs = 0;
    uint64_t p50Ns = 0;
    uint64_t p99Ns = 0;
    uint64_t p999Ns = 0;
    uint64_t maxNs = 0;
};

LatencyStats computeStats(std::vector<uint64_t> latencies) {
    LatencyStats stats;
    if (latencies.empty()) return stats;
    std::sort(latencies.begin(), latencies.end());
    auto pct = [&](double p) -> uint64_t {
        size_t idx = static_cast<size_t>(p / 100.0 * (latencies.size() - 1));
        return latencies[idx];
    };
    double sum = 0;
    for (auto v : latencies) sum += static_cast<double>(v);
    stats.meanNs = sum / static_cast<double>(latencies.size());
    stats.p50Ns = pct(50.0);
    stats.p99Ns = pct(99.0);
    stats.p999Ns = pct(99.9);
    stats.maxNs = latencies.back();
    return stats;
}

// Network-side counters, owned and only ever written by the network thread;
// read by main() only after the network thread has joined.
struct NetworkStats {
    uint64_t received = 0;
    uint64_t gapsDetected = 0;
    uint64_t messagesLostToGaps = 0;
};

// Producer: connects, parses the live FIX stream, and pushes every
// successfully parsed trade onto the ring buffer. Sequence-gap detection
// happens here (immediately after parse, while lastSeq is single-threaded
// state) rather than on the matching thread, so it reflects exactly what the
// wire delivered, not what the matching thread happened to get around to.
void runNetworkThread(int fd, SPSCRingBuffer<TimestampedTrade>& ring, NetworkStats& stats,
                       std::atomic<bool>& networkDone) {
    FixReader reader(fd);
    FixTradeFields msg;
    uint64_t lastSeq = 0;

    while (reader.nextMessage(msg)) {
        ++stats.received;
        if (lastSeq != 0 && msg.seq != lastSeq + 1) {
            ++stats.gapsDetected;
            stats.messagesLostToGaps += (msg.seq - lastSeq - 1);
        }
        lastSeq = msg.seq;

        TimestampedTrade tt{msg, Clock::now()};
        while (!ring.push(tt)) {
            // Full: spin. The matching thread does strictly less work per
            // item than network I/O + FIX parsing, so backpressure here
            // would indicate the matching side is unexpectedly slow, not
            // steady-state behavior.
        }
    }
    networkDone.store(true, std::memory_order_release);
}

} // namespace

int main(int argc, char** argv) {
    if (argc < 4) {
        std::fprintf(stderr, "usage: %s <host> <port> <expectedEventCount> [jsonlOutPath]\n", argv[0]);
        return 1;
    }
    std::string host = argv[1];
    int port = std::atoi(argv[2]);
    uint64_t expectedCount = std::stoull(argv[3]);
    std::string jsonlPath = (argc > 4) ? argv[4] : "";

    int fd = ::socket(AF_INET, SOCK_STREAM, 0);
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(static_cast<uint16_t>(port));
    ::inet_pton(AF_INET, host.c_str(), &addr.sin_addr);

    // Server may not be listening yet (bench script starts it just before
    // this client) -- brief bounded retry rather than a fixed sleep.
    bool connected = false;
    for (int attempt = 0; attempt < 100 && !connected; ++attempt) {
        if (::connect(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) == 0) {
            connected = true;
        } else {
            ::usleep(10'000);
        }
    }
    if (!connected) {
        std::fprintf(stderr, "feed_client: could not connect to %s:%d\n", host.c_str(), port);
        return 1;
    }

    std::ofstream jsonlOut;
    if (!jsonlPath.empty()) {
        jsonlOut.open(jsonlPath, std::ios::out | std::ios::trunc);
        if (!jsonlOut) {
            std::fprintf(stderr, "feed_client: could not open %s for writing\n", jsonlPath.c_str());
            return 1;
        }
    }

    PoolNodeAllocator alloc(static_cast<size_t>(expectedCount) + 1024);
    OrderBook<PoolNodeAllocator> book(std::move(alloc));

    // Same seed/replenish logic as bench_engine.cpp's real-data replay (see
    // lob/replay_session.hpp) -- one shared implementation for both the
    // in-process CSV replay and this live network pipeline.
    ReplaySession session(/*startId=*/1, /*rngSeed=*/1234567);
    session.seed(book, /*mid=*/5'000'000, /*levelsPerSide=*/2000, /*maxQty=*/50'000);
    OrderId tradeId = 2'000'000'000;

    // Capacity sized well above any realistic single-day trade count so the
    // network thread is never artificially throttled by a full buffer --
    // this pipeline measures steady-state handoff cost and real network/FIX
    // jitter, not ring-buffer backpressure.
    SPSCRingBuffer<TimestampedTrade> ring(1 << 20);
    NetworkStats netStats;
    std::atomic<bool> networkDone{false};

    auto wallStart = Clock::now();
    std::thread network(runNetworkThread, fd, std::ref(ring), std::ref(netStats), std::ref(networkDone));

    std::vector<uint64_t> queueWaitNs;
    std::vector<uint64_t> engineNs;
    uint64_t processed = 0;
    uint64_t matched = 0;

    TimestampedTrade tt;
    while (true) {
        if (!ring.pop(tt)) {
            if (networkDone.load(std::memory_order_acquire)) {
                // One last drain in case the network thread finished and
                // pushed its final item between our pop() and the done-flag
                // check above.
                if (!ring.pop(tt)) break;
            } else {
                continue;
            }
        }

        auto dequeuedAt = Clock::now();
        queueWaitNs.push_back(static_cast<uint64_t>(
            std::chrono::duration_cast<std::chrono::nanoseconds>(dequeuedAt - tt.enqueuedAt).count()));

        const FixTradeFields& msg = tt.fix;
        Side side = (msg.side == '1') ? Side::Buy : Side::Sell; // real FIX Side codes

        Qty bidQtyBefore = book.hasBid() ? book.bestBidQty() : 0;
        Qty askQtyBefore = book.hasAsk() ? book.bestAskQty() : 0;

        auto fills = book.submitLimit(tradeId++, side, msg.price, msg.qty, session.seq++);
        auto processedAt = Clock::now();
        engineNs.push_back(static_cast<uint64_t>(
            std::chrono::duration_cast<std::chrono::nanoseconds>(processedAt - dequeuedAt).count()));
        bool didMatch = !fills.empty();
        if (didMatch) ++matched;
        ++processed;

        if (jsonlOut) {
            jsonlOut << "{\"seq\":" << msg.seq << ",\"price\":" << msg.price << ",\"qty\":" << msg.qty
                      << ",\"is_buy\":" << (side == Side::Buy ? "true" : "false")
                      << ",\"bid_qty_before\":" << bidQtyBefore << ",\"ask_qty_before\":" << askQtyBefore
                      << ",\"matched\":" << (didMatch ? "true" : "false") << "}\n";
        }

        if (processed % 2000 == 0 && book.hasBid() && book.hasAsk()) {
            Price mid = (book.bestBid() + book.bestAsk()) / 2;
            session.seed(book, mid, /*levelsPerSide=*/50, /*maxQty=*/20'000);
        }
    }
    network.join();
    auto wallEnd = Clock::now();
    ::close(fd);
    if (jsonlOut) jsonlOut.close();

    double wallSec = std::chrono::duration<double>(wallEnd - wallStart).count();
    LatencyStats queueStats = computeStats(queueWaitNs);
    LatencyStats engineStats = computeStats(engineNs);

    std::printf("---- UNIFIED LIVE PIPELINE (FIX 4.4 over TCP -> SPSCRingBuffer -> matching engine) ----\n");
    std::printf("messages received:       %llu\n", (unsigned long long)netStats.received);
    std::printf("expected (server-side):  %llu\n", (unsigned long long)expectedCount);
    std::printf("gaps detected:           %llu (%llu total messages lost to gaps)\n",
                (unsigned long long)netStats.gapsDetected, (unsigned long long)netStats.messagesLostToGaps);
    std::printf("matched top-of-book:     %llu (%.1f%%)\n", (unsigned long long)matched,
                100.0 * static_cast<double>(matched) / static_cast<double>(processed));
    std::printf("wall time:               %.4f s\n", wallSec);
    std::printf("throughput:              %.0f msgs/sec\n", static_cast<double>(processed) / wallSec);
    std::printf("queue-wait mean (network+parse -> ring buffer -> matching handoff): %.1f ns\n",
                queueStats.meanNs);
    std::printf("queue-wait p99:          %llu ns\n", (unsigned long long)queueStats.p99Ns);
    std::printf("engine latency mean (dequeue->processed, comparable to bench_engine's synthetic "
                "concurrent mode): %.1f ns\n",
                engineStats.meanNs);
    std::printf("engine latency p50:      %llu ns\n", (unsigned long long)engineStats.p50Ns);
    std::printf("engine latency p99:      %llu ns\n", (unsigned long long)engineStats.p99Ns);
    std::printf("engine latency p99.9:    %llu ns\n", (unsigned long long)engineStats.p999Ns);
    std::printf("final book state:        %zu resting orders\n", book.orderCount());
    if (!jsonlPath.empty()) {
        std::printf("pipeline output:         %llu records written to %s\n",
                    (unsigned long long)processed, jsonlPath.c_str());
    }

    // Sanity check exposed via exit code for the CI/gap-recovery test: gaps
    // were detected, none crashed the client, and (received + lost) should
    // reconcile with what the server actually generated.
    bool reconciled = (netStats.received + netStats.messagesLostToGaps == expectedCount);
    if (!reconciled) {
        std::fprintf(stderr,
                      "feed_client: RECONCILIATION MISMATCH: received(%llu) + lost(%llu) != expected(%llu)\n",
                      (unsigned long long)netStats.received, (unsigned long long)netStats.messagesLostToGaps,
                      (unsigned long long)expectedCount);
        return 1;
    }
    return 0;
}
