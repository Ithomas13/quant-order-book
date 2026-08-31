"""Loads the JSONL trade log emitted by the unified C++ pipeline
(bench/feed_client.cpp) so the Python research layer can compute signals
over the SAME network+FIX+SPSC+matching run instead of re-deriving book
imbalance with its own separate replay.

Context on why this coexists with engine_backtest.run_engine_replay rather
than replacing it: run_engine_replay is the fast, in-process pybind11
replay that the agent loop (signal_agent.py), the ML predictor
(ml_predictor.py), and the MCP server (mcp_server.py) all depend on for
quick iteration -- rewiring those three onto a JSONL file produced by a
separately-run C++ binary would trade a fast in-process call for a
multi-process build/run step, for components where that tradeoff isn't
worth it. This loader exists for the opposite case: verifying that the
statistical machinery (backtest_engine_signal in engine_backtest.py) gives
the same kind of result when driven by the actual live network pipeline's
output, which is the point of building that pipeline in the first place.
See research/run_from_pipeline.py for the CLI that exercises this.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

# Must match bench/csv_replay.hpp and the FIX fixed-point encoding in
# include/lob/fix_protocol.hpp: price ticks are real-dollar-price * 100.
PRICE_SCALE = 100.0


def load_pipeline_jsonl(path: str | Path) -> pd.DataFrame:
    """Reads one JSON object per line into a DataFrame. Raises ValueError if
    the file is empty or missing the expected columns -- a malformed
    pipeline run should fail loudly here, not silently produce an empty
    signal sweep downstream."""
    rows = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))

    if not rows:
        raise ValueError(f"{path}: no records found")

    df = pd.DataFrame(rows)
    required = {"seq", "price", "qty", "is_buy", "bid_qty_before", "ask_qty_before", "matched"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"{path}: missing expected columns {missing}")
    return df


def pipeline_replay_arrays(df: pd.DataFrame) -> dict:
    """Converts the raw pipeline DataFrame into the same (imbalance, price)
    array shape run_engine_replay() returns, so backtest_engine_signal()
    (research/engine_backtest.py) works identically regardless of which
    replay produced the arrays.

    `imbalance[i]` uses bid_qty_before/ask_qty_before -- the book state the
    C++ pipeline observed immediately BEFORE processing trade i, recorded by
    feed_client.cpp before it calls submitLimit() -- so this carries the same
    no-lookahead guarantee run_engine_replay's Python-side replay documents.
    """
    bid = df["bid_qty_before"].to_numpy(dtype=np.float64)
    ask = df["ask_qty_before"].to_numpy(dtype=np.float64)
    total = bid + ask
    with np.errstate(invalid="ignore", divide="ignore"):
        imbalance = np.where(total > 0, (bid - ask) / total, np.nan)

    price_dollars = df["price"].to_numpy(dtype=np.float64) / PRICE_SCALE
    matched = int(df["matched"].sum())

    return {
        "imbalance": imbalance,
        "price": price_dollars,
        "n": len(df),
        "matched": matched,
    }


def load_from_pipeline(path: str | Path) -> dict:
    """Convenience wrapper: load_pipeline_jsonl + pipeline_replay_arrays in
    one call, mirroring engine_backtest.run_engine_replay's call shape."""
    return pipeline_replay_arrays(load_pipeline_jsonl(path))
