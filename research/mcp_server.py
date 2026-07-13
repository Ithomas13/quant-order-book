"""MCP server exposing the C++ matching engine and backtester as agent tools.

Design note (read before assuming this is wired into signal_agent.py's inner
loop): the LangGraph research loop calls engine_backtest.py's functions
directly, in-process — that's the right choice for a tight iteration loop
that runs dozens of times per session, where MCP's process/IPC overhead would
be pure cost with no benefit. This server exists for a different, real
purpose: exposing the SAME engine/backtester capabilities over the standard
Model Context Protocol so ANY MCP-compatible agent host (Claude Desktop,
another LangGraph agent, a completely different tool) can drive this engine
without importing this repo's Python at all. That is what "MCP tool
exposure" is actually for — external interoperability, not mandatory
internal plumbing. See research/test_mcp_server.py for a real client that
connects to this server over stdio and calls its tools end-to-end.

Run standalone:
    research/.venv/bin/python research/mcp_server.py
Or via the MCP Inspector / any MCP client that spawns it over stdio.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from mcp.server.fastmcp import FastMCP

from signal_agent import load_trades
from engine_backtest import run_engine_replay, backtest_engine_signal

mcp = FastMCP("quant-order-book")

# Simple in-process cache so repeated tool calls against the same CSV don't
# re-run the (fast, but non-zero) engine replay every time — same "compute
# once, sweep cheaply" principle as the LangGraph loop.
_replay_cache: dict[str, dict] = {}


@mcp.tool()
def run_replay(csv_path: str, seed: int = 1234567) -> dict:
    """Replays a Binance aggTrades CSV through the real C++ matching engine,
    computing the book-imbalance feature series. Must be called before
    backtest_signal for a given csv_path. Returns replay stats (not the raw
    feature arrays — those stay server-side and are reused by backtest_signal).
    """
    df = load_trades(csv_path)
    result = run_engine_replay(df, seed=seed, progress_every=0)
    _replay_cache[csv_path] = result
    return {
        "n": result["n"],
        "matched": result["matched"],
        "events_per_sec": result["events_per_sec"],
        "elapsed_sec": result["elapsed_sec"],
        "final_order_count": result["final_order_count"],
    }


@mcp.tool()
def backtest_signal(csv_path: str, window: int, horizon: int = 50) -> dict:
    """Backtests one EMA-smoothing-window variant of the book-imbalance signal
    against the cached engine replay for csv_path (call run_replay first).
    Returns train/test hit-rate stats and economic-significance stats
    (expected value per trade after a modeled realistic trading cost).
    """
    if csv_path not in _replay_cache:
        return {"error": f"No cached replay for {csv_path}; call run_replay first."}
    replay = _replay_cache[csv_path]
    return backtest_engine_signal(replay["imbalance"], replay["price"], window, horizon)


@mcp.tool()
def list_replay_cache() -> list[str]:
    """Lists CSV paths that have an active cached engine replay in this server."""
    return list(_replay_cache.keys())


if __name__ == "__main__":
    mcp.run()
