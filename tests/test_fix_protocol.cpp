// Correctness test for the FIX 4.4 tag=value encoder/decoder
// (include/lob/fix_protocol.hpp): round-trip fidelity, checksum corruption
// detection, and the two failure modes that make STREAMING FIX parsing
// nontrivial (unlike the earlier fixed-size binary struct) -- a message
// split across multiple socket reads, and multiple messages arriving in a
// single read. Uses a real AF_UNIX socketpair (an actual duplex byte
// stream, just not over IP) so FixReader is exercised against real
// short-read behavior, not a fake in-memory buffer.

#include <cstdio>
#include <cstring>
#include <string>
#include <sys/socket.h>
#include <unistd.h>

#include "lob/fix_protocol.hpp"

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

FixTradeFields sampleFields(uint64_t seq) {
    FixTradeFields f;
    f.seq = seq;
    f.side = '1';
    f.price = 6305025; // $63050.25 at 2-decimal fixed point (scale 100)
    f.qty = 150000000; // 1.5 BTC at 8-decimal fixed point (scale 1e8)
    f.transactTimeUs = 1234567890123ULL;
    return f;
}

void rewriteChecksum(std::string& msg) {
    size_t checksumFieldStart = msg.rfind("10=");
    unsigned int sum = 0;
    for (size_t i = 0; i < checksumFieldStart; ++i) sum += static_cast<unsigned char>(msg[i]);

    char checksumBuf[4];
    std::snprintf(checksumBuf, sizeof(checksumBuf), "%03u", sum % 256);
    msg.replace(checksumFieldStart + 3, 3, checksumBuf);
}

bool decodeSingleMessage(const std::string& encoded, FixTradeFields& decoded) {
    int sockets[2];
    if (::socketpair(AF_UNIX, SOCK_STREAM, 0, sockets) != 0) return false;
    ::write(sockets[0], encoded.data(), encoded.size());
    ::shutdown(sockets[0], SHUT_WR);

    FixReader reader(sockets[1]);
    bool ok = reader.nextMessage(decoded);

    ::close(sockets[0]);
    ::close(sockets[1]);
    return ok;
}

void test_encode_decode_round_trip() {
    std::string encoded = encodeFixTrade(sampleFields(42));

    // Sanity: real FIX structure markers are present.
    check(encoded.find("8=FIX.4.4\x01") == 0, "message should start with BeginString");
    check(encoded.find("35=X\x01") != std::string::npos, "MsgType should be X (Market Data Incremental Refresh)");
    check(encoded.rfind("10=") == encoded.size() - 7, "CheckSum should be the final field, 3 digits + SOH");

    int sockets[2];
    check(::socketpair(AF_UNIX, SOCK_STREAM, 0, sockets) == 0, "socketpair should succeed");
    check(::write(sockets[0], encoded.data(), encoded.size()) == static_cast<ssize_t>(encoded.size()),
          "full message should write in one call on a fresh socketpair");

    FixReader reader(sockets[1]);
    FixTradeFields decoded;
    check(reader.nextMessage(decoded), "a well-formed message should decode successfully");
    check(decoded.seq == 42, "seq should round-trip");
    check(decoded.side == '1', "side should round-trip");
    check(decoded.price == 6305025, "price should round-trip through decimal-string encoding");
    check(decoded.qty == 150000000, "qty should round-trip through decimal-string encoding");
    check(decoded.transactTimeUs == 1234567890123ULL, "transactTimeUs should round-trip");

    ::close(sockets[0]);
    ::close(sockets[1]);
}

void test_checksum_corruption_detected() {
    std::string encoded = encodeFixTrade(sampleFields(7));
    // Flip a byte in the middle of the body (a price digit) without fixing
    // up the checksum -- simulates real transport-level corruption.
    size_t corruptAt = encoded.find("270=") + 5;
    encoded[corruptAt] = (encoded[corruptAt] == '0') ? '9' : '0';

    int sockets[2];
    ::socketpair(AF_UNIX, SOCK_STREAM, 0, sockets);
    ::write(sockets[0], encoded.data(), encoded.size());

    FixReader reader(sockets[1]);
    FixTradeFields decoded;
    check(!reader.nextMessage(decoded), "a corrupted message should fail checksum validation, not decode silently");

    ::close(sockets[0]);
    ::close(sockets[1]);
}

void test_malformed_body_length_fails_cleanly() {
    std::string encoded = encodeFixTrade(sampleFields(8));
    size_t bodyLenStart = encoded.find("9=") + 2;
    size_t bodyLenEnd = encoded.find(kSOH, bodyLenStart);
    encoded.replace(bodyLenStart, bodyLenEnd - bodyLenStart, bodyLenEnd - bodyLenStart, 'x');

    FixTradeFields decoded;
    check(!decodeSingleMessage(encoded, decoded), "malformed BodyLength should fail cleanly without throwing");
}

void test_body_length_with_suffix_fails_cleanly() {
    std::string encoded = encodeFixTrade(sampleFields(14));
    size_t bodyLenStart = encoded.find("9=") + 2;
    size_t bodyLenEnd = encoded.find(kSOH, bodyLenStart);
    encoded.insert(bodyLenEnd, "x");

    FixTradeFields decoded;
    check(!decodeSingleMessage(encoded, decoded), "BodyLength with trailing text should fail, not parse a prefix");
}

void test_bad_begin_string_fails_cleanly() {
    std::string encoded = encodeFixTrade(sampleFields(15));
    encoded.replace(2, 7, "FIX.4.2");
    rewriteChecksum(encoded);

    FixTradeFields decoded;
    check(!decodeSingleMessage(encoded, decoded), "unsupported BeginString should fail cleanly");
}

void test_bad_message_type_fails_cleanly() {
    std::string encoded = encodeFixTrade(sampleFields(16));
    size_t msgTypeStart = encoded.find("35=") + 3;
    encoded.replace(msgTypeStart, 1, "D");
    rewriteChecksum(encoded);

    FixTradeFields decoded;
    check(!decodeSingleMessage(encoded, decoded), "unsupported MsgType should fail cleanly");
}

void test_bad_md_entry_type_fails_cleanly() {
    std::string encoded = encodeFixTrade(sampleFields(17));
    size_t entryTypeStart = encoded.find("269=") + 4;
    encoded.replace(entryTypeStart, 1, "0");
    rewriteChecksum(encoded);

    FixTradeFields decoded;
    check(!decodeSingleMessage(encoded, decoded), "unsupported MDEntryType should fail cleanly");
}

void test_malformed_numeric_field_fails_cleanly() {
    std::string encoded = encodeFixTrade(sampleFields(9));
    size_t priceStart = encoded.find("270=") + 4;
    size_t priceEnd = encoded.find(kSOH, priceStart);
    encoded.replace(priceStart, priceEnd - priceStart, "BADPRICE");
    rewriteChecksum(encoded);

    FixTradeFields decoded;
    check(!decodeSingleMessage(encoded, decoded), "malformed numeric field should fail cleanly after checksum passes");
}

void test_numeric_field_with_suffix_fails_cleanly() {
    std::string encoded = encodeFixTrade(sampleFields(10));
    size_t priceStart = encoded.find("270=") + 4;
    size_t priceEnd = encoded.find(kSOH, priceStart);
    encoded.replace(priceStart, priceEnd - priceStart, "63050.25USD");
    rewriteChecksum(encoded);

    FixTradeFields decoded;
    check(!decodeSingleMessage(encoded, decoded), "numeric field with trailing text should fail, not parse a prefix");
}

void test_invalid_side_fails_cleanly() {
    std::string encoded = encodeFixTrade(sampleFields(11));
    size_t sideStart = encoded.find("54=") + 3;
    encoded.replace(sideStart, 1, "9");
    rewriteChecksum(encoded);

    FixTradeFields decoded;
    check(!decodeSingleMessage(encoded, decoded), "invalid FIX Side code should fail cleanly");
}

void test_non_positive_price_or_qty_fails_cleanly() {
    std::string zeroPrice = encodeFixTrade(sampleFields(12));
    size_t priceStart = zeroPrice.find("270=") + 4;
    size_t priceEnd = zeroPrice.find(kSOH, priceStart);
    zeroPrice.replace(priceStart, priceEnd - priceStart, "0.00");
    rewriteChecksum(zeroPrice);

    FixTradeFields decoded;
    check(!decodeSingleMessage(zeroPrice, decoded), "zero price should be rejected");

    std::string negativeQty = encodeFixTrade(sampleFields(13));
    size_t qtyStart = negativeQty.find("271=") + 4;
    size_t qtyEnd = negativeQty.find(kSOH, qtyStart);
    negativeQty.replace(qtyStart, qtyEnd - qtyStart, "-1.00000000");
    rewriteChecksum(negativeQty);

    check(!decodeSingleMessage(negativeQty, decoded), "negative quantity should be rejected");
}

// The failure mode a fixed-size binary struct never has to handle: the OS
// can hand a reader any chunking of the underlying bytes it wants. A
// correct streaming parser must reassemble messages regardless.
void test_message_split_across_multiple_reads() {
    std::string encoded = encodeFixTrade(sampleFields(99));

    int sockets[2];
    ::socketpair(AF_UNIX, SOCK_STREAM, 0, sockets);

    // Write it in small, deliberately awkward chunks (including splits
    // mid-tag) rather than one call.
    size_t chunkSize = 7;
    for (size_t i = 0; i < encoded.size(); i += chunkSize) {
        size_t n = std::min(chunkSize, encoded.size() - i);
        ::write(sockets[0], encoded.data() + i, n);
    }

    FixReader reader(sockets[1]);
    FixTradeFields decoded;
    check(reader.nextMessage(decoded), "a message split across many small writes should still decode");
    check(decoded.seq == 99, "seq should be correct even when the message arrived fragmented");

    ::close(sockets[0]);
    ::close(sockets[1]);
}

// The other failure mode a fixed-size struct never has to handle: multiple
// complete messages arriving concatenated in a single read() call.
void test_multiple_messages_in_one_read() {
    std::string batch = encodeFixTrade(sampleFields(1)) + encodeFixTrade(sampleFields(2))
                       + encodeFixTrade(sampleFields(3));

    int sockets[2];
    ::socketpair(AF_UNIX, SOCK_STREAM, 0, sockets);
    ::write(sockets[0], batch.data(), batch.size());

    FixReader reader(sockets[1]);
    FixTradeFields a, b, c;
    check(reader.nextMessage(a) && a.seq == 1, "first of three batched messages should decode in order");
    check(reader.nextMessage(b) && b.seq == 2, "second of three batched messages should decode in order");
    check(reader.nextMessage(c) && c.seq == 3, "third of three batched messages should decode in order");

    ::close(sockets[0]);
    ::close(sockets[1]);
}

} // namespace

int main() {
    test_encode_decode_round_trip();
    test_checksum_corruption_detected();
    test_malformed_body_length_fails_cleanly();
    test_body_length_with_suffix_fails_cleanly();
    test_bad_begin_string_fails_cleanly();
    test_bad_message_type_fails_cleanly();
    test_bad_md_entry_type_fails_cleanly();
    test_malformed_numeric_field_fails_cleanly();
    test_numeric_field_with_suffix_fails_cleanly();
    test_invalid_side_fails_cleanly();
    test_non_positive_price_or_qty_fails_cleanly();
    test_message_split_across_multiple_reads();
    test_multiple_messages_in_one_read();

    std::printf("%d/%d checks passed\n", g_checks - g_failures, g_checks);
    if (g_failures > 0) {
        std::printf("%d FAILURES\n", g_failures);
        return 1;
    }
    std::printf("ALL TESTS PASSED\n");
    return 0;
}
