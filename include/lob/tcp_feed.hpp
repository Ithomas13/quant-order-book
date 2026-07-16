#pragma once

// Raw-socket I/O helpers shared by the live feed handler. The actual wire
// protocol (real FIX 4.4 tag=value encoding) lives in fix_protocol.hpp,
// which uses these; this file only has the "read/write exactly n bytes"
// primitives every raw-socket protocol implementation needs, POSIX sockets
// only, no external networking library.

#include <cerrno>
#include <cstdint>
#include <cstring>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

namespace lob {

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

} // namespace lob
