"""Real engine-backed signal computation (Phase 4/10 of the project plan).

Before this file, the agent's backtester computed order-flow-imbalance from
raw trade rows in pandas — a signal any script could compute from the CSV
alone, with no matching engine involved. This file replaces that with a
signal that is only computable BECAUSE a live order book exists: top-of-book
QUANTITY IMBALANCE (best_bid_qty vs best_ask_qty), read from the real
pybind11-bound C++ engine while it processes real trade flow. You cannot get
this from the trade tape by hand — it requires an actual maintained book,
which is what Phases 1-4 built.

Design: the engine replay (submit every deduplicated real trade as aggressor
flow, recording book-imbalance before each submission) is run ONCE per
process — it's path-dependent and the expensive part. Different
agent-proposed EMA smoothing windows are then swept cheaply over the cached
(imbalance, price) arrays in pandas, exactly like real quant research
(expensive feature computation once, cheap parameter sweep on top).
"""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent.parent / "python"))
import lob_py  # noqa: E402

PRICE_SCALE = 100.0     # matches bench/csv_replay.hpp: 1 tick = $0.01
QTY_SCALE = 1e8         # matches bench/csv_replay.hpp: 1 unit = 1e-8 BTC


def run_engine_replay(df: pd.DataFrame, pool_capacity: int = 200_000,
                       replenish_every: int = 2000, replenish_levels: int = 50,
                       seed: int = 1234567, progress_every: int = 100_000) -> dict:
    """Replays deduplicated real trades through the actual C++ engine.

    Returns raw arrays (imbalance, price) plus replay stats. `imbalance[i]`
    is the book state observed immediately BEFORE trade i is submitted (never
    peeking at the trade's own effect on the book — that would leak the
    label), or NaN if one side of the book was empty at that point.
    """
    rng = np.random.default_rng(seed)
    book = lob_py.OrderBook(pool_capacity)
    next_id = [1_000_000_000]
    seq = [0]

    def seed_liquidity(mid_ticks: int, levels: int, max_qty: int) -> None:
        for i in range(1, levels + 1):
            bid_qty = int(rng.integers(100, max_qty))
            ask_qty = int(rng.integers(100, max_qty))
            book.submit_limit(next_id[0], lob_py.Side.Buy, mid_ticks - i, bid_qty, seq[0])
            next_id[0] += 1
            seq[0] += 1
            book.submit_limit(next_id[0], lob_py.Side.Sell, mid_ticks + i, ask_qty, seq[0])
            next_id[0] += 1
            seq[0] += 1

    prices = df["price"].to_numpy()
    qtys = df["qty"].to_numpy()
    is_buy = (~df["is_buyer_maker"].to_numpy())  # taker bought -> aggressor side is Buy

    price_ticks = np.round(prices * PRICE_SCALE).astype(np.int64)
    qty_units = np.maximum(1, np.round(qtys * QTY_SCALE).astype(np.int64))

    n = len(df)
    seed_liquidity(int(price_ticks[0]), levels=2000, max_qty=50_000)

    imbalance = np.full(n, np.nan)
    matched = 0
    t0 = time.perf_counter()

    for i in range(n):
        if book.has_bid() and book.has_ask():
            bb = book.best_bid_qty()
            ba = book.best_ask_qty()
            total = bb + ba
            if total > 0:
                imbalance[i] = (bb - ba) / total

        side = lob_py.Side.Buy if is_buy[i] else lob_py.Side.Sell
        fills = book.submit_limit(next_id[0], side, int(price_ticks[i]), int(qty_units[i]), seq[0])
        next_id[0] += 1
        seq[0] += 1
        if fills:
            matched += 1

        if i % replenish_every == 0 and book.has_bid() and book.has_ask():
            mid = (book.best_bid() + book.best_ask()) // 2
            seed_liquidity(int(mid), levels=replenish_levels, max_qty=20_000)

        if progress_every and i > 0 and i % progress_every == 0:
            elapsed = time.perf_counter() - t0
            rate = i / elapsed
            print(f"  engine replay: {i}/{n} events ({rate:.0f} events/sec)", file=sys.stderr)

    elapsed = time.perf_counter() - t0
    return {
        "imbalance": imbalance,
        "price": prices,
        "n": n,
        "matched": matched,
        "elapsed_sec": elapsed,
        "events_per_sec": n / elapsed if elapsed > 0 else float("nan"),
        "final_order_count": book.order_count(),
    }


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def hit_rate_stats(signal_sign, future_sign, indices) -> dict:
    if len(indices) == 0:
        return {"n": 0, "hit_rate": None, "z": None, "p_value": None}
    hits = int((signal_sign[indices] == future_sign[indices]).sum())
    n = int(len(indices))
    hr = hits / n
    z = (hr - 0.5) / math.sqrt(0.25 / n)
    p = 2.0 * (1.0 - norm_cdf(abs(z)))
    return {"n": n, "hits": hits, "hit_rate": hr, "z": z, "p_value": p}


TAKER_FEE_BPS = 10.0  # 0.10% per side — Binance's standard (non-VIP) spot taker fee tier


def economic_stats(price: np.ndarray, future_price: np.ndarray, hit_rate, indices,
                    taker_fee_bps: float = TAKER_FEE_BPS) -> dict:
    """Rough economic-significance check: is the statistical edge big enough to
    survive a realistic round-trip trading cost? This is deliberately simple
    (no slippage/queue-position modeling, symmetric fee assumption, no
    maker-rebate tiers) — it is a floor, not a full backtest P&L, but it is a
    REAL number computed from data, not an assumption that costs don't exist.
    """
    if len(indices) == 0 or hit_rate is None:
        return {"avg_abs_move_dollars": None, "avg_price_level": None,
                "round_trip_cost_dollars": None, "ev_per_trade_dollars": None,
                "economically_significant": False}

    abs_moves = np.abs(future_price[indices] - price[indices])
    avg_abs_move = float(np.mean(abs_moves))
    avg_price_level = float(np.mean(price[indices]))
    round_trip_cost = 2.0 * (taker_fee_bps / 10_000.0) * avg_price_level
    ev_per_trade = (2.0 * hit_rate - 1.0) * avg_abs_move - round_trip_cost

    return {
        "avg_abs_move_dollars": avg_abs_move,
        "avg_price_level": avg_price_level,
        "round_trip_cost_dollars": round_trip_cost,
        "ev_per_trade_dollars": ev_per_trade,
        "economically_significant": ev_per_trade > 0,
    }


def backtest_engine_signal(imbalance: np.ndarray, price: np.ndarray, window: int,
                            horizon: int) -> dict:
    """Sweeps one EMA smoothing window over the cached, engine-computed raw
    imbalance series — this part is cheap and does NOT touch the C++ engine
    again; only run_engine_replay() does that, once, up front.
    """
    smoothed = pd.Series(imbalance).ewm(span=window, min_periods=window).mean().to_numpy()

    n = len(price)
    future_price = np.full(n, np.nan)
    if n > horizon:
        future_price[: n - horizon] = price[horizon:]

    future_sign = np.where(np.isnan(future_price), 0, np.sign(future_price - price)).astype(int)
    signal_sign = np.where(np.isnan(smoothed), 0, np.sign(smoothed)).astype(int)

    valid = (~np.isnan(smoothed)) & (~np.isnan(future_price)) & (signal_sign != 0) & (future_sign != 0)
    idx = np.nonzero(valid)[0]
    split = int(len(idx) * 0.7)
    train_idx, test_idx = idx[:split], idx[split:]

    test_stats = hit_rate_stats(signal_sign, future_sign, test_idx)
    test_economics = economic_stats(price, future_price, test_stats["hit_rate"], test_idx)

    # Raw per-trade series for the autocorrelation-robust / deflated-Sharpe
    # guardrail (research/stats_guardrails.py) — the aggregated test_stats
    # above lose the ordering and per-trade PnL needed to test for serial
    # correlation or compute a real Sharpe ratio, so these arrays are handed
    # back alongside the summary stats rather than only the summary.
    test_hits = (signal_sign[test_idx] == future_sign[test_idx]).astype(float) if len(test_idx) else np.array([])
    round_trip_cost = test_economics.get("round_trip_cost_dollars") or 0.0
    test_pnl = (signal_sign[test_idx].astype(float) * (future_price[test_idx] - price[test_idx])
                - round_trip_cost) if len(test_idx) else np.array([])

    return {
        "window": window,
        "horizon": horizon,
        "train": hit_rate_stats(signal_sign, future_sign, train_idx),
        "test": test_stats,
        "test_economics": test_economics,
        "test_hits": test_hits,
        "test_pnl": test_pnl,
    }
