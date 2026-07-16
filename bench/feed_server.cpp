// Streams real Binance aggTrades over a raw TCP socket as a sequence-numbered
// FIX 4.4 Market Data Incremental Refresh stream (see include/lob/fix_protocol.hpp
// for exactly what's real FIX vs. simplified), one connection at a time.
// Deliberately drops a configurable fraction of messages (simulating real
// packet/UDP-multicast loss -- the client never sees the skipped sequence
// numbers, exactly like a real feed with lossy transport) so the client's
// gap-detection path is exercised against a real, non-contrived failure, not
// a synthetic unit test.
//
// usage: feed_server <port> <csv-path> [limit] [dropRatio]

#include <arpa/inet.h>
#include <cstdio>
#include <cstdlib>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <random>
#include <sys/socket.h>
#include <unistd.h>

#include "csv_replay.hpp"
#include "lob/fix_protocol.hpp"
#include "lob/tcp_feed.hpp"

int main(int argc, char** argv) {
    if (argc < 3) {
        std::fprintf(stderr, "usage: %s <port> <csv-path> [limit] [dropRatio]\n", argv[0]);
        return 1;
    }
    int port = std::atoi(argv[1]);
    std::string csvPath = argv[2];
    size_t limit = (argc > 3) ? std::stoull(argv[3]) : 0;
    double dropRatio = (argc > 4) ? std::stod(argv[4]) : 0.02;

    auto events = bench::loadAggTrades(csvPath, limit);
    if (events.empty()) {
        std::fprintf(stderr, "no events loaded from %s\n", csvPath.c_str());
        return 1;
    }
    std::fprintf(stderr, "feed_server: loaded %zu events, dropRatio=%.3f\n", events.size(), dropRatio);

    int listenFd = ::socket(AF_INET, SOCK_STREAM, 0);
    int yes = 1;
    ::setsockopt(listenFd, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));

    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = htons(static_cast<uint16_t>(port));
    if (::bind(listenFd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) {
        std::perror("bind");
        return 1;
    }
    ::listen(listenFd, 1);
    std::fprintf(stderr, "feed_server: listening on 127.0.0.1:%d\n", port);

    int clientFd = ::accept(listenFd, nullptr, nullptr);
    if (clientFd < 0) {
        std::perror("accept");
        return 1;
    }
    int nodelay = 1;
    ::setsockopt(clientFd, IPPROTO_TCP, TCP_NODELAY, &nodelay, sizeof(nodelay));

    std::mt19937_64 rng(9999);
    std::uniform_real_distribution<double> unit(0.0, 1.0);

    uint64_t seq = 0;
    size_t dropped = 0;
    for (const auto& ev : events) {
        ++seq;
        if (unit(rng) < dropRatio) {
            ++dropped; // intentionally never sent -- client must notice the seq gap
            continue;
        }
        lob::FixTradeFields f;
        f.seq = seq;
        f.side = (ev.aggressorSide == lob::Side::Buy) ? '1' : '2'; // real FIX Side codes
        f.price = ev.price;
        f.qty = ev.qty;
        f.transactTimeUs = ev.transactTimeUs;
        std::string encoded = lob::encodeFixTrade(f);
        if (!lob::writeExact(clientFd, encoded.data(), encoded.size())) {
            std::fprintf(stderr, "feed_server: client disconnected early\n");
            break;
        }
    }

    std::fprintf(stderr, "feed_server: sent %zu, dropped %zu (%.2f%%), done\n", events.size() - dropped,
                 dropped, 100.0 * static_cast<double>(dropped) / static_cast<double>(events.size()));
    ::close(clientFd);
    ::close(listenFd);
    return 0;
}
