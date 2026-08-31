"""CLI: runs the same EMA-imbalance signal sweep and statistical guardrails
as research/signal_agent.py, but driven by the JSONL output of the real
unified C++ pipeline (bench/feed_client.cpp: FIX 4.4 over TCP -> SPSC ring
buffer -> matching engine) instead of a fresh in-process pybind11 replay.

This is what closes the loop the rest of the unification work opened up:
the pipeline's SPSC-buffered, FIX-parsed, network-delivered trade stream is
not just a latency demo -- its own book-imbalance signal is statistically
evaluated with the exact same guardrails (Newey-West autocorrelation
correction, deflated Sharpe) the pybind11-driven research path uses.

usage:
    ./build/feed_server <port> <csv> [limit] [dropRatio] &
    ./build/feed_client 127.0.0.1 <port> <expectedCount> /tmp/pipeline.jsonl
    research/.venv/bin/python research/run_from_pipeline.py /tmp/pipeline.jsonl
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
from scipy import stats as scipy_stats

sys.path.insert(0, str(Path(__file__).parent))
from engine_backtest import backtest_engine_signal  # noqa: E402
from load_pipeline_output import load_from_pipeline  # noqa: E402
from stats_guardrails import deflated_sharpe_ratio, newey_west_hit_rate_test  # noqa: E402

HORIZON = 50  # matches signal_agent.py's HORIZON -- same forward-looking label definition
CANDIDATE_WINDOWS = [5, 10, 20, 40, 80]  # a fixed sweep grid, standing in for the agent's
                                          # proposal loop, so this script needs no LLM backend


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("jsonl_path", help="JSONL file written by bench/feed_client.cpp")
    args = parser.parse_args()

    replay = load_from_pipeline(args.jsonl_path)
    print(f"Loaded {replay['n']} pipeline-processed trades "
          f"({replay['matched']} matched top-of-book, "
          f"{100.0 * replay['matched'] / replay['n']:.1f}%)", file=sys.stderr)

    sharpes: list[float] = []
    per_window = []
    for window in CANDIDATE_WINDOWS:
        result = backtest_engine_signal(replay["imbalance"], replay["price"], window, HORIZON)
        test_hits = result.pop("test_hits")
        pnl = result.pop("test_pnl")

        nw = newey_west_hit_rate_test(test_hits, lags=HORIZON - 1)
        if len(pnl) >= 30 and float(np.std(pnl)) > 0:
            sharpe = float(np.mean(pnl) / np.std(pnl))
            skew = float(scipy_stats.skew(pnl))
            kurt = float(scipy_stats.kurtosis(pnl, fisher=False))
        else:
            sharpe, skew, kurt = 0.0, 0.0, 3.0
        sharpes.append(sharpe)

        per_window.append({
            "window": window,
            "test_n": result["test"]["n"],
            "hit_rate": result["test"]["hit_rate"],
            "p_naive": result["test"]["p_value"],
            "p_newey_west": nw["p_nw"],
            "variance_inflation": nw["variance_inflation"],
            "economically_significant": result["test_economics"]["economically_significant"],
            "sharpe": sharpe,
            "skew": skew,
            "kurtosis": kurt,
            "n_returns": len(pnl),
        })

    n_trials = len(CANDIDATE_WINDOWS)
    bonferroni_alpha = 0.05 / n_trials
    sharpe_var = float(np.var(sharpes)) if len(sharpes) >= 2 else 0.05 ** 2

    print(f"\n{'window':>7} {'n':>6} {'hit_rate':>9} {'p_naive':>9} {'p_nw':>9} "
          f"{'var_infl':>9} {'econ_sig':>9} {'sharpe':>8}")
    for row in per_window:
        hr = f"{row['hit_rate']:.3f}" if row["hit_rate"] is not None else "n/a"
        pn = f"{row['p_naive']:.4f}" if row["p_naive"] is not None else "n/a"
        pnw = f"{row['p_newey_west']:.4f}" if row["p_newey_west"] is not None else "n/a"
        vi = f"{row['variance_inflation']:.2f}" if row["variance_inflation"] is not None else "n/a"
        print(f"{row['window']:>7} {row['test_n']:>6} {hr:>9} {pn:>9} {pnw:>9} "
              f"{vi:>9} {str(row['economically_significant']):>9} {row['sharpe']:>8.3f}")

    print(f"\nBonferroni-corrected alpha ({n_trials} windows tried): {bonferroni_alpha:.5f}")

    best = max(per_window, key=lambda r: r["sharpe"])
    dsr = deflated_sharpe_ratio(
        observed_sharpe=best["sharpe"], n_trials=n_trials, n_returns=best["n_returns"],
        skew=best["skew"], kurtosis=best["kurtosis"], sharpe_variance_across_trials=sharpe_var,
    )
    print(f"Best window by raw Sharpe: {best['window']} (sharpe={best['sharpe']:.3f})")
    if dsr["dsr"] is not None:
        print(f"Deflated Sharpe ratio (probability true Sharpe > 0, corrected for "
              f"{n_trials}-window selection + skew/kurtosis): {dsr['dsr']:.3f}")
    else:
        print("Deflated Sharpe ratio: not computable (insufficient returns/trials)")

    any_promotable = any(
        r["p_newey_west"] is not None and r["p_newey_west"] < bonferroni_alpha
        and r["hit_rate"] is not None and r["hit_rate"] > 0.5
        and r["economically_significant"]
        for r in per_window
    )
    print(f"\nAny window passes all three gates (NW-significant, hit_rate>0.5, "
          f"economically significant): {any_promotable}")


if __name__ == "__main__":
    main()
