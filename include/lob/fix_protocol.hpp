#pragma once

// Real FIX 4.4 tag=value wire encoding for the live feed handler, replacing
// the earlier fixed-size binary struct (see git history / CHANGELOG.md).
// Uses real FIX Market Data Incremental Refresh (MsgType=X) tags:
//   8=BeginString  9=BodyLength  35=MsgType  34=MsgSeqNum  52=SendingTime
//   55=Symbol  269=MDEntryType (0=Bid,1=Offer,2=Trade)  270=MDEntryPx
//   271=MDEntrySize  54=Side (1=Buy,2=Sell)  10=CheckSum
//
// What's real vs. simplified, stated plainly:
//   - Field tags, SOH (0x01) delimiters, BodyLength computation, and the
//     mod-256 checksum are the actual FIX 4.4 rules, not invented.
//   - SendingTime (52) is emitted as a raw microsecond integer, not full
//     FIX UTCTimestamp format (YYYYMMDD-HH:MM:SS.sss) -- simplified on
//     purpose to avoid a second, orthogonal string-formatting exercise.
//   - This is not a live exchange session (no Logon/Heartbeat/ResendRequest
//     session-layer messages) -- only the application-layer message
//     encoding and the stream framing problem it creates.
//
// The framing problem this solves is real and non-trivial: FIX has no
// fixed message size, so a receiver must parse BeginString, read BodyLength
// to know how many more bytes belong to this message, then verify the
// trailing checksum -- and a single socket read() can return a partial
// message, multiple messages concatenated, or a message split across two
// reads. FixReader below handles all three, which the project's earlier
// fixed-size-struct framing (see git history) did not have to.

#include <cstdint>
#include <cstdio>
#include <stdexcept>
#include <string>
#include <vector>

#include "tcp_feed.hpp"

namespace lob {

constexpr char kSOH = '\x01';

inline std::string formatFixedPoint(int64_t ticks, double scale, int decimals) {
    char buf[64];
    std::snprintf(buf, sizeof(buf), "%.*f", decimals, static_cast<double>(ticks) / scale);
    return std::string(buf);
}

inline int64_t parseFixedPoint(const std::string& s, double scale) {
    size_t parsedChars = 0;
    const double value = std::stod(s, &parsedChars);
    if (parsedChars != s.size()) {
        throw std::invalid_argument("fixed-point field contains trailing characters");
    }
    return static_cast<int64_t>(value * scale + (value >= 0 ? 0.5 : -0.5));
}

inline bool parseUnsignedStrict(const std::string& s, uint64_t& out) {
    if (s.empty()) return false;
    uint64_t value = 0;
    for (char c : s) {
        if (c < '0' || c > '9') return false;
        value = value * 10 + static_cast<uint64_t>(c - '0');
    }
    out = value;
    return true;
}

// Builds one FIX field "tag=value\x01".
inline std::string fixField(int tag, const std::string& value) {
    return std::to_string(tag) + "=" + value + kSOH;
}

struct FixTradeFields {
    uint64_t seq;
    char side;  // '1' = Buy, '2' = Sell (real FIX side codes)
    int64_t price;
    uint64_t qty;
    uint64_t transactTimeUs;
};

// Encodes one Market Data Incremental Refresh message carrying a single
// trade print. Real BodyLength/CheckSum computation, not placeholder values.
inline std::string encodeFixTrade(const FixTradeFields& f, const std::string& symbol = "BTCUSDT") {
    std::string body;
    body += fixField(35, "X");                                             // MsgType = Market Data Incr. Refresh
    body += fixField(34, std::to_string(f.seq));                           // MsgSeqNum
    body += fixField(52, std::to_string(f.transactTimeUs));                // SendingTime (simplified, see header note)
    body += fixField(55, symbol);                                          // Symbol
    body += fixField(269, "2");                                            // MDEntryType = Trade
    body += fixField(270, formatFixedPoint(f.price, 100.0, 2));            // MDEntryPx
    body += fixField(271, formatFixedPoint(f.qty, 1e8, 8));                // MDEntrySize
    body += fixField(54, std::string(1, f.side));                          // Side

    std::string head = fixField(8, "FIX.4.4") + fixField(9, std::to_string(body.size()));
    std::string preChecksum = head + body;

    unsigned int sum = 0;
    for (unsigned char c : preChecksum) sum += c;
    char checksumBuf[4];
    std::snprintf(checksumBuf, sizeof(checksumBuf), "%03u", sum % 256);

    return preChecksum + fixField(10, checksumBuf);
}

// Buffers bytes from a socket and parses complete FIX messages out of the
// stream, handling partial reads and multiple-messages-per-read the same
// way a real FIX engine's parsing loop has to.
class FixReader {
public:
    explicit FixReader(int fd) : fd_(fd) {}

    // Returns false on disconnect/error/checksum mismatch (fatal desync,
    // same as a real FIX session would treat a bad checksum).
    bool nextMessage(FixTradeFields& out) {
        // Ensure buffer has "8=FIX.4.4<SOH>9=" at minimum.
        if (!fillUntil("9=")) return false;
        const std::string begin = fixField(8, "FIX.4.4");
        if (buf_.rfind(begin, 0) != 0) return false;

        size_t bodyLenStart = buf_.find("9=", tagSearchStart_);
        size_t bodyLenValStart = bodyLenStart + 2;
        size_t sohAfterBodyLen = findSohFrom(bodyLenValStart);
        while (sohAfterBodyLen == std::string::npos) {
            if (!readMore()) return false;
            sohAfterBodyLen = findSohFrom(bodyLenValStart);
        }
        uint64_t bodyLen = 0;
        if (!parseUnsignedStrict(buf_.substr(bodyLenValStart, sohAfterBodyLen - bodyLenValStart), bodyLen)) {
            return false;
        }

        // Total message = everything up to end of body (sohAfterBodyLen+1
        // marks start of body) + bodyLen bytes + trailing "10=XXX<SOH>" (7 bytes).
        size_t bodyStart = sohAfterBodyLen + 1;
        size_t msgEnd = bodyStart + static_cast<size_t>(bodyLen) + 7;
        while (buf_.size() < msgEnd) {
            if (!readMore()) return false;
        }

        std::string msg = buf_.substr(0, msgEnd);
        buf_.erase(0, msgEnd);
        tagSearchStart_ = 0;

        return decode(msg, out);
    }

private:
    bool fillUntil(const std::string& marker) {
        while (buf_.find(marker) == std::string::npos) {
            if (!readMore()) return false;
        }
        return true;
    }

    size_t findSohFrom(size_t pos) const {
        return buf_.find(kSOH, pos);
    }

    bool readMore() {
        char chunk[4096];
        ssize_t r = ::read(fd_, chunk, sizeof(chunk));
        if (r <= 0) return false;
        buf_.append(chunk, static_cast<size_t>(r));
        return true;
    }

    static bool decode(const std::string& msg, FixTradeFields& out) {
        try {
            // Verify checksum first -- a corrupt message is a distinct failure
            // mode from a sequence gap (dropped message) and must not be
            // silently trusted just because framing happened to parse.
            size_t checksumFieldStart = msg.rfind("10=");
            if (checksumFieldStart == std::string::npos) return false;
            if (checksumFieldStart + 7 != msg.size()) return false;
            if (msg[checksumFieldStart + 6] != kSOH) return false;
            uint64_t claimedChecksum = 0;
            if (!parseUnsignedStrict(msg.substr(checksumFieldStart + 3, 3), claimedChecksum)) return false;
            unsigned int actualSum = 0;
            for (size_t i = 0; i < checksumFieldStart; ++i) actualSum += static_cast<unsigned char>(msg[i]);
            if (actualSum % 256 != claimedChecksum) return false;

            auto fieldValue = [&](int tag) -> std::string {
                std::string key = std::to_string(tag) + "=";
                size_t pos = 0;
                while (pos < msg.size()) {
                    size_t sohPos = msg.find(kSOH, pos);
                    if (sohPos == std::string::npos) break;
                    std::string field = msg.substr(pos, sohPos - pos);
                    if (field.rfind(key, 0) == 0) return field.substr(key.size());
                    pos = sohPos + 1;
                }
                return "";
            };

            if (fieldValue(8) != "FIX.4.4") return false;
            if (fieldValue(35) != "X") return false;
            if (fieldValue(269) != "2") return false;
            uint64_t seq = 0;
            uint64_t transactTimeUs = 0;
            if (!parseUnsignedStrict(fieldValue(34), seq)) return false;
            if (!parseUnsignedStrict(fieldValue(52), transactTimeUs)) return false;
            out.seq = seq;
            out.transactTimeUs = transactTimeUs;
            out.price = parseFixedPoint(fieldValue(270), 100.0);
            int64_t parsedQty = parseFixedPoint(fieldValue(271), 1e8);
            if (out.price <= 0 || parsedQty <= 0) return false;
            out.qty = static_cast<uint64_t>(parsedQty);
            std::string sideStr = fieldValue(54);
            if (sideStr.size() != 1 || (sideStr[0] != '1' && sideStr[0] != '2')) return false;
            out.side = sideStr[0];
            return true;
        } catch (...) {
            return false;
        }
    }

    int fd_;
    std::string buf_;
    size_t tagSearchStart_ = 0;
};

} // namespace lob
