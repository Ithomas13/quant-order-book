// Connects to feed_server, consumes the sequence-numbered FIX 4.4 Market Data
// Incremental Refresh stream (see include/lob/fix_protocol.hpp), detects
// gaps (a jump in MsgSeqNum means the server dropped messages -- there is no
// resend/ResendRequest in this transport, so the client's job is to notice,
// count, and keep processing rather than silently miss trades or crash on
// the jump), rejects any message with a bad checksum (a distinct corruption
// failure mode from a sequence gap), and feeds every valid received trade
// into the real matching engine as aggressor order flow (same submitLimit
// path bench_engine.cpp uses for the in-process replay). Measures wall-clock
// throughput of the full network-in-the-loop path, which is deliberately not
// compared to the in-process replay number -- they are different things
// (network I/O and FIX parsing are still in the receive path here), not a
// before/after claim.
//
// usage: feed_client <host> <port> <expectedEventCount>

#include <arpa/inet.h>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <netinet/in.h>
#include <string>
#include <sys/socket.h>
#include <unistd.h>

#include "lob/allocator.hpp"
#include "lob/fix_protocol.hpp"
#include "lob/order_book.hpp"

using namespace lob;
using Clock = std::chrono::steady_clock;

int main(int argc, char** argv) {
    if (argc < 4) {
        std::fprintf(stderr, "usage: %s <host> <port> <expectedEventCount>\n", argv[0]);
        return 1;
    }
    std::string host = argv[1];
    int port = std::atoi(argv[2]);
    uint64_t expectedCount = std::stoull(argv[3]);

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

    PoolNodeAllocator alloc(static_cast<size_t>(expectedCount) + 1024);
    OrderBook<PoolNodeAllocator> book(std::move(alloc));

    // Seed some resting liquidity so trades have something to match against,
    // same idea as bench_engine.cpp's in-process real-data replay.
    OrderId nextId = 1;
    Timestamp seq = 0;
    for (int i = 1; i <= 2000; ++i) {
        book.submitLimit(nextId++, Side::Buy, 5'000'000 - i, 50'000, seq++);
        book.submitLimit(nextId++, Side::Sell, 5'000'000 + i, 50'000, seq++);
    }

    uint64_t lastSeq = 0;
    uint64_t received = 0;
    uint64_t gapsDetected = 0;
    uint64_t messagesLostToGaps = 0;
    uint64_t matched = 0;
    OrderId tradeId = 2'000'000'000;

    auto start = Clock::now();
    FixReader reader(fd);
    FixTradeFields msg;
    while (reader.nextMessage(msg)) {
        ++received;
        if (lastSeq != 0 && msg.seq != lastSeq + 1) {
            ++gapsDetected;
            messagesLostToGaps += (msg.seq - lastSeq - 1);
        }
        lastSeq = msg.seq;

        Side side = (msg.side == '1') ? Side::Buy : Side::Sell; // real FIX Side codes
        auto fills = book.submitLimit(tradeId++, side, msg.price, msg.qty, seq++);
        if (!fills.empty()) ++matched;

        if (received % 2000 == 0 && book.hasBid() && book.hasAsk()) {
            Price mid = (book.bestBid() + book.bestAsk()) / 2;
            for (int i = 1; i <= 50; ++i) {
                book.submitLimit(nextId++, Side::Buy, mid - i, 20'000, seq++);
                book.submitLimit(nextId++, Side::Sell, mid + i, 20'000, seq++);
            }
        }
    }
    auto end = Clock::now();
    ::close(fd);

    double wallSec = std::chrono::duration<double>(end - start).count();
    std::printf("---- LIVE FIX 4.4 FEED (real network I/O, real FIX tag=value wire format, sequence-gap detection) ----\n");
    std::printf("messages received:       %llu\n", (unsigned long long)received);
    std::printf("expected (server-side):  %llu\n", (unsigned long long)expectedCount);
    std::printf("gaps detected:           %llu (%llu total messages lost to gaps)\n",
                (unsigned long long)gapsDetected, (unsigned long long)messagesLostToGaps);
    std::printf("matched top-of-book:     %llu (%.1f%%)\n", (unsigned long long)matched,
                100.0 * static_cast<double>(matched) / static_cast<double>(received));
    std::printf("wall time:               %.4f s\n", wallSec);
    std::printf("throughput:              %.0f msgs/sec\n", static_cast<double>(received) / wallSec);
    std::printf("final book state:        %zu resting orders\n", book.orderCount());

    // Sanity check exposed via exit code for the CI/gap-recovery test: gaps
    // were detected, none crashed the client, and (received + lost) should
    // reconcile with what the server actually generated.
    bool reconciled = (received + messagesLostToGaps == expectedCount);
    if (!reconciled) {
        std::fprintf(stderr,
                      "feed_client: RECONCILIATION MISMATCH: received(%llu) + lost(%llu) != expected(%llu)\n",
                      (unsigned long long)received, (unsigned long long)messagesLostToGaps,
                      (unsigned long long)expectedCount);
        return 1;
    }
    return 0;
}
