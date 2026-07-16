#pragma once

// Minimal framed message protocol for a "live" market-data feed over a raw
// TCP socket. Deliberately not a real exchange protocol (no FIX, no
// Binance/Coinbase-specific WebSocket framing) -- this models the general
// shape every real feed handler has to solve: a sequence-numbered stream
// that can drop or reorder messages, which the client must detect and
// recover from. POSIX sockets only, no external networking library.

#include <cerrno>
#include <cstdint>
#include <cstring>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

namespace lob {

#pragma pack(push, 1)
struct FeedMessage {
    uint32_t magic = 0x4C4F4221; // 'LOB!' -- lets the client sanity-check framing
    uint64_t seq;                // monotonic per-server sequence number, may skip on drop
    uint8_t side;                // 0 = Buy, 1 = Sell (matches lob::Side)
    int64_t price;
    uint64_t qty;
    uint64_t transactTimeUs;
};
#pragma pack(pop)

static_assert(sizeof(FeedMessage) == 4 + 8 + 1 + 8 + 8 + 8, "FeedMessage must stay POD/packed");

// Reads exactly n bytes or returns false on EOF/error (short reads on a TCP
// stream socket are normal, not an error -- this is the standard "readAll"
// pattern every raw-socket feed handler needs).
inline bool readExact(int fd, void* buf, size_t n) {
    auto* p = static_cast<uint8_t*>(buf);
    size_t got = 0;
    while (got < n) {
        ssize_t r = ::read(fd, p + got, n - got);
        if (r <= 0) {
            if (r < 0 && errno == EINTR) continue;
            return false;
        }
        got += static_cast<size_t>(r);
    }
    return true;
}

inline bool writeExact(int fd, const void* buf, size_t n) {
    const auto* p = static_cast<const uint8_t*>(buf);
    size_t sent = 0;
    while (sent < n) {
        ssize_t w = ::write(fd, p + sent, n - sent);
        if (w <= 0) {
            if (w < 0 && errno == EINTR) continue;
            return false;
        }
        sent += static_cast<size_t>(w);
    }
    return true;
}

inline bool sendFeedMessage(int fd, const FeedMessage& msg) {
    return writeExact(fd, &msg, sizeof(msg));
}

// Returns false on disconnect/error, or if the magic bytes don't match
// (protocol desync -- treated as fatal, same as a real feed handler would).
inline bool recvFeedMessage(int fd, FeedMessage& out) {
    if (!readExact(fd, &out, sizeof(out))) return false;
    return out.magic == FeedMessage{}.magic;
}

} // namespace lob
