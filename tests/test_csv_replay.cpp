// Correctness tests for Binance aggTrades CSV replay parsing. The replay
// benchmark should be strict about numeric fields so malformed rows do not
// quietly become plausible market data.

#include <cstdio>
#include <fstream>
#include <string>

#include "bench/csv_replay.hpp"
#include "lob/types.hpp"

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

void writeFixture(const std::string& path) {
    std::ofstream out(path);
    out << "1,63050.25,1.50000000,10,11,1234567890123,true,true\n";
    out << "2,63051.00USD,0.25000000,12,13,1234567890124,false,true\n";
    out << "3,63052.00,0.10000000,14,15,1234567890125x,false,true\n";
    out << "4,0.00,0.10000000,16,17,1234567890126,false,true\n";
    out << "5,63053.00,-0.10000000,18,19,1234567890127,false,true\n";
    out << "6,63054.00,0.000000004,20,21,1234567890128,false,true\n";
    out << "7,63055.50,0.25000000,22,23,1234567890129,0,true\n";
}

void test_strict_loader_skips_malformed_rows() {
    const std::string path = "build/test_csv_replay_input.csv";
    writeFixture(path);

    auto events = bench::loadAggTrades(path);

    check(events.size() == 2, "loader should keep only well-formed positive rows");
    if (events.size() == 2) {
        check(events[0].price == 6'305'025, "first price should round to cents");
        check(events[0].qty == 150'000'000, "first quantity should round to satoshis");
        check(events[0].aggressorSide == lob::Side::Sell, "buyer-maker true means seller aggressor");
        check(events[0].transactTimeUs == 1'234'567'890'123ULL, "timestamp should parse exactly");

        check(events[1].price == 6'305'550, "second valid price should parse");
        check(events[1].aggressorSide == lob::Side::Buy, "buyer-maker false/0 means buyer aggressor");
    }
}

void test_limit_applies_to_loaded_events() {
    const std::string path = "build/test_csv_replay_input.csv";
    writeFixture(path);

    auto events = bench::loadAggTrades(path, 1);

    check(events.size() == 1, "limit should cap accepted events, not raw CSV rows");
}

} // namespace

int main() {
    test_strict_loader_skips_malformed_rows();
    test_limit_applies_to_loaded_events();

    std::printf("%d/%d checks passed\n", g_checks - g_failures, g_checks);
    if (g_failures > 0) {
        std::printf("%d FAILURES\n", g_failures);
        return 1;
    }
    std::printf("ALL TESTS PASSED\n");
    return 0;
}
