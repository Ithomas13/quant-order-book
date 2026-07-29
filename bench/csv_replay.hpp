#pragma once

// Loads a Binance spot aggTrades CSV (data.binance.vision format, no header):
//   agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time_us,is_buyer_maker,is_best_match
//
// Each row is a REAL executed trade print, not a full L2/L3 order-book update
// (Binance does not give those away for free). We replay it as aggressor order
// flow against a seeded synthetic resting book: is_buyer_maker == true means the
// buyer was resting and the seller was the aggressor, so the replayed incoming
// order is a Sell at that price/qty, and vice versa. This is real market data
// driving the engine's price/qty/arrival distribution and gives a genuine
// "processed N real market events" scale number — it does not (and does not
// claim to) reconstruct the exact historical order book depth.

#include <cstdint>
#include <cmath>
#include <fstream>
#include <stdexcept>
#include <sstream>
#include <string>
#include <vector>

#include "lob/types.hpp"

namespace bench {

struct TradeEvent {
    lob::Price price; // fixed-point: real price * kPriceScale, rounded to nearest tick
    lob::Qty qty;      // fixed-point: real quantity * kQtyScale, rounded to nearest unit
    lob::Side aggressorSide;
    uint64_t transactTimeUs;
};

constexpr double kPriceScale = 100.0;   // 1 tick = $0.01
constexpr double kQtyScale = 1e8;       // 1 unit = 1e-8 BTC (a satoshi)

inline double parseDoubleStrict(const std::string& s) {
    size_t parsedChars = 0;
    double value = std::stod(s, &parsedChars);
    if (parsedChars != s.size() || !std::isfinite(value)) {
        throw std::invalid_argument("invalid numeric field");
    }
    return value;
}

inline uint64_t parseUnsignedStrict(const std::string& s) {
    if (s.empty()) throw std::invalid_argument("empty unsigned field");
    uint64_t value = 0;
    for (char c : s) {
        if (c < '0' || c > '9') throw std::invalid_argument("invalid unsigned field");
        value = value * 10 + static_cast<uint64_t>(c - '0');
    }
    return value;
}

// Loads up to `limit` rows (0 = all). Malformed rows are skipped.
inline std::vector<TradeEvent> loadAggTrades(const std::string& path, size_t limit = 0) {
    std::vector<TradeEvent> events;
    std::ifstream file(path);
    if (!file.is_open()) return events;

    std::string line;
    while (std::getline(file, line)) {
        if (limit != 0 && events.size() >= limit) break;
        if (line.empty()) continue;

        std::stringstream ss(line);
        std::string field;
        std::vector<std::string> cols;
        while (std::getline(ss, field, ',')) cols.push_back(field);
        if (cols.size() < 7) continue;

        try {
            double price = parseDoubleStrict(cols[1]);
            double qty = parseDoubleStrict(cols[2]);
            uint64_t transactTimeUs = parseUnsignedStrict(cols[5]);
            if (price <= 0.0 || qty <= 0.0) continue;
            bool isBuyerMaker = (cols[6] == "True" || cols[6] == "true" || cols[6] == "1");

            TradeEvent ev;
            ev.price = static_cast<lob::Price>(price * kPriceScale + 0.5);
            ev.qty = static_cast<lob::Qty>(qty * kQtyScale + 0.5);
            if (ev.price <= 0 || ev.qty == 0) continue;
            ev.aggressorSide = isBuyerMaker ? lob::Side::Sell : lob::Side::Buy;
            ev.transactTimeUs = transactTimeUs;
            events.push_back(ev);
        } catch (...) {
            continue; // skip malformed row rather than aborting the whole replay
        }
    }
    return events;
}

} // namespace bench
