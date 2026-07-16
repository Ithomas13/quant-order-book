"""ML micro-price predictor: trains a model to predict short-horizon price
direction from engine-computed order-flow features, then runs its
predictions through the EXACT SAME rigor pipeline the LLM-proposed EMA
signals go through (research/stats_guardrails.py, research/engine_backtest.py
economic_stats) -- same Newey-West-robust significance test, same deflated
Sharpe ratio, same transaction-cost floor.

Why route an ML model through the same guardrails as a hand-tuned EMA
signal: the whole point of this project's guardrail layer is that it
doesn't care where a candidate signal came from -- a human-tuned smoothing
window and a trained classifier are both just "a function that predicts
direction," and both have to clear the identical bar before being called
real. Building a separate, more lenient standard for the ML model would
undercut the project's own "trust the guardrails, not the signal source"
principle.

Methodology, stated up front (the failure modes this deliberately guards
against):
  - STRICT time-ordered train/val/test split (60/20/20). No shuffling --
    shuffling a time series before splitting leaks future information into
    training, which is the single most common way an ML backtest lies to
    itself.
  - Feature scaler is fit on the TRAIN split only, then applied to val/test.
    Fitting on the full dataset (including test) is a second, subtler form
    of the same leakage.
  - Two model families (logistic regression, gradient boosting) are
    compared on the VALIDATION split only. The final reported test-set
    metrics come from whichever model won on validation -- test data is
    touched exactly once, for the final number, never for model selection.
  - The chosen model's test-set predictions are then run through the same
    guardrail gates as everything else in this project (see
    research/stats_guardrails.py), including Newey-West-robust
    significance (the labels here overlap by HORIZON-1 trades, same
    autocorrelation problem as the EMA sweep), deflated Sharpe (with
    n_trials=2 for the two model families actually compared), and the
    transaction-cost floor.

Run: research/.venv/bin/python research/ml_predictor.py --csv <path>
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats as scipy_stats
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, roc_auc_score
from sklearn.preprocessing import StandardScaler

sys.path.insert(0, str(Path(__file__).parent))

from engine_backtest import TAKER_FEE_BPS, economic_stats, run_engine_replay
from signal_agent import HORIZON, load_trades
from stats_guardrails import deflated_sharpe_ratio, newey_west_hit_rate_test

MIN_TEST_SAMPLES = 200


def build_features(imbalance: np.ndarray, price: np.ndarray) -> pd.DataFrame:
    """Engineers a small, defensible feature set from the engine-computed
    imbalance series and price series -- no re-running the C++ engine here,
    same "expensive part runs once" discipline as backtest_engine_signal.
    """
    s_imb = pd.Series(imbalance)
    s_price = pd.Series(price)

    features = pd.DataFrame({
        "imbalance_raw": s_imb,
        "imbalance_ema_5": s_imb.ewm(span=5, min_periods=5).mean(),
        "imbalance_ema_20": s_imb.ewm(span=20, min_periods=20).mean(),
        "imbalance_ema_50": s_imb.ewm(span=50, min_periods=50).mean(),
        # Short-term momentum: fractional price change over the last 10 trades.
        "momentum_10": s_price.pct_change(10),
        # Short-term realized volatility: rolling std of 1-trade returns.
        "realized_vol_20": s_price.pct_change().rolling(20).std(),
    })
    return features


def time_ordered_split(n: int, train_frac: float = 0.6, val_frac: float = 0.2):
    """Strict time-ordered split -- train indices are all earlier in time
    than val indices, which are all earlier than test indices. No shuffling.
    """
    train_end = int(n * train_frac)
    val_end = int(n * (train_frac + val_frac))
    train_idx = np.arange(0, train_end)
    val_idx = np.arange(train_end, val_end)
    test_idx = np.arange(val_end, n)
    return train_idx, val_idx, test_idx


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", default="data/BTCUSDT-aggTrades-2026-07-10.csv")
    parser.add_argument("--out", default="research/ml_predictor_results.json")
    args = parser.parse_args()

    df = load_trades(args.csv)
    replay = run_engine_replay(df)
    print(f"Engine replay: {replay['n']} events, {replay['matched']} matched top-of-book "
          f"({100 * replay['matched'] / replay['n']:.1f}%), {replay['events_per_sec']:.0f} events/sec\n")

    price = replay["price"]
    imbalance = replay["imbalance"]
    n = len(price)

    features = build_features(imbalance, price)
    future_price = np.full(n, np.nan)
    future_price[: n - HORIZON] = price[HORIZON:]
    label = np.where(np.isnan(future_price), np.nan, np.sign(future_price - price))

    features["label"] = label
    features["price"] = price
    features["future_price"] = future_price
    valid = features.drop(columns=["label", "price", "future_price"]).notna().all(axis=1) \
        & features["label"].notna() & (features["label"] != 0)
    clean = features[valid].reset_index(drop=True)
    print(f"{len(clean)}/{n} rows usable after dropping feature-warmup/horizon NaNs and zero-labels.\n")

    feature_cols = ["imbalance_raw", "imbalance_ema_5", "imbalance_ema_20", "imbalance_ema_50",
                     "momentum_10", "realized_vol_20"]
    X = clean[feature_cols].to_numpy()
    y = (clean["label"].to_numpy() > 0).astype(int)  # 1 = up, 0 = down
    clean_price = clean["price"].to_numpy()
    clean_future_price = clean["future_price"].to_numpy()

    train_idx, val_idx, test_idx = time_ordered_split(len(clean))
    print(f"Time-ordered split: train={len(train_idx)} val={len(val_idx)} test={len(test_idx)}\n")

    scaler = StandardScaler().fit(X[train_idx])  # fit on TRAIN ONLY -- see module docstring
    X_train, X_val, X_test = scaler.transform(X[train_idx]), scaler.transform(X[val_idx]), scaler.transform(X[test_idx])
    y_train, y_val, y_test = y[train_idx], y[val_idx], y[test_idx]

    candidates = {
        "logistic_regression": LogisticRegression(max_iter=1000, C=1.0),
        "gradient_boosting": GradientBoostingClassifier(n_estimators=100, max_depth=3, random_state=42),
    }

    val_scores = {}
    for name, model in candidates.items():
        model.fit(X_train, y_train)
        val_pred = model.predict(X_val)
        val_acc = accuracy_score(y_val, val_pred)
        val_scores[name] = val_acc
        print(f"  [val] {name}: accuracy={val_acc:.4f}")

    chosen_name = max(val_scores, key=val_scores.get)
    chosen_model = candidates[chosen_name]
    print(f"\nChosen model (highest val accuracy, selected BEFORE touching test): {chosen_name}\n")

    # Test data touched exactly once, here, for the final reported numbers.
    test_pred = chosen_model.predict(X_test)
    test_proba = chosen_model.predict_proba(X_test)[:, 1]
    test_acc = accuracy_score(y_test, test_pred)
    test_auc = roc_auc_score(y_test, test_proba)
    print(f"[test, touched once] {chosen_name}: accuracy={test_acc:.4f} auc={test_auc:.4f}")

    # Run the chosen model's test predictions through the SAME guardrail
    # pipeline as the EMA sweep (research/signal_agent.py:guardrail_node).
    signal_sign = np.where(test_pred == 1, 1, -1)
    future_sign = np.sign(clean_future_price[test_idx] - clean_price[test_idx]).astype(int)
    hits = (signal_sign == future_sign).astype(float)
    hit_rate = float(hits.mean())
    n_test = len(hits)

    nw = newey_west_hit_rate_test(hits, lags=HORIZON - 1)
    bonferroni_alpha = 0.05  # single final model reported, not swept -- no multiple-testing correction needed here
    statistically_significant = bool(
        n_test >= MIN_TEST_SAMPLES and nw["p_nw"] is not None and nw["p_nw"] < bonferroni_alpha and hit_rate > 0.5
    )

    econ = economic_stats(clean_price, clean_future_price, hit_rate, test_idx, taker_fee_bps=TAKER_FEE_BPS)

    pnl = (signal_sign.astype(float) * (clean_future_price[test_idx] - clean_price[test_idx])
           - (econ.get("round_trip_cost_dollars") or 0.0))
    if len(pnl) >= 30 and float(np.std(pnl)) > 0:
        observed_sharpe = float(np.mean(pnl) / np.std(pnl))
        skew = float(scipy_stats.skew(pnl))
        kurt = float(scipy_stats.kurtosis(pnl, fisher=False))
    else:
        observed_sharpe, skew, kurt = 0.0, 0.0, 3.0
    # n_trials=2: the two model families actually compared this session
    # (logistic regression, gradient boosting) -- honestly scoped to what
    # was really tried, not borrowed from the unrelated 15-window EMA sweep.
    dsr = deflated_sharpe_ratio(observed_sharpe=observed_sharpe, n_trials=2, n_returns=len(pnl),
                                 skew=skew, kurtosis=kurt, sharpe_variance_across_trials=0.05 ** 2)
    deflated_sharpe_significant = bool(dsr["dsr"] is not None and dsr["dsr"] > 0.95)

    promoted = statistically_significant and deflated_sharpe_significant and bool(econ.get("economically_significant"))

    print(f"\nGuardrail results on the {chosen_name} test-set predictions:")
    print(f"  hit_rate={hit_rate:.4f} on n={n_test}")
    print(f"  naive p-value={nw['p_naive']:.6f}  Newey-West-robust p-value={nw['p_nw']:.6f} "
          f"(variance inflation {nw['variance_inflation']:.2f}x)")
    print(f"  statistically_significant (NW-robust)={statistically_significant}")
    print(f"  deflated Sharpe={dsr['dsr']:.6f}  deflated_sharpe_significant={deflated_sharpe_significant}")
    print(f"  ev_per_trade_dollars={econ.get('ev_per_trade_dollars')}  "
          f"economically_significant={econ.get('economically_significant')}")
    print(f"  PROMOTED={promoted}")

    result = {
        "csv": args.csv,
        "n_events_replayed": replay["n"],
        "n_usable_rows": len(clean),
        "split": {"train": len(train_idx), "val": len(val_idx), "test": len(test_idx)},
        "val_accuracy": val_scores,
        "chosen_model": chosen_name,
        "test_accuracy": test_acc,
        "test_auc": test_auc,
        "test_hit_rate": hit_rate,
        "newey_west": nw,
        "deflated_sharpe": dsr,
        "economics": econ,
        "statistically_significant": statistically_significant,
        "deflated_sharpe_significant": deflated_sharpe_significant,
        "economically_significant": bool(econ.get("economically_significant")),
        "promoted": promoted,
    }
    Path(args.out).write_text(json.dumps(result, indent=2, default=float))
    print(f"\nFull results: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
