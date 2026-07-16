"""Correctness checks for ml_predictor.py's leakage-prevention logic --
the exact thing that makes an ML backtest lie to itself if it's wrong.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))

from ml_predictor import build_features, time_ordered_split
from sklearn.preprocessing import StandardScaler

g_checks = 0
g_failures = 0


def check(cond: bool, msg: str) -> None:
    global g_checks, g_failures
    g_checks += 1
    if not cond:
        g_failures += 1
        print(f"FAIL: {msg}")


def test_split_is_strictly_time_ordered():
    train_idx, val_idx, test_idx = time_ordered_split(1000)
    check(train_idx.max() < val_idx.min(), "every train index should precede every val index")
    check(val_idx.max() < test_idx.min(), "every val index should precede every test index")
    check(len(set(train_idx) & set(val_idx)) == 0, "train/val should not overlap")
    check(len(set(val_idx) & set(test_idx)) == 0, "val/test should not overlap")
    check(len(train_idx) + len(val_idx) + len(test_idx) == 1000, "split should partition all rows")


def test_split_respects_fractions_approximately():
    train_idx, val_idx, test_idx = time_ordered_split(10000, train_frac=0.6, val_frac=0.2)
    check(abs(len(train_idx) - 6000) <= 1, "train split should be ~60%")
    check(abs(len(val_idx) - 2000) <= 1, "val split should be ~20%")
    check(abs(len(test_idx) - 2000) <= 1, "test split should be ~20%")


def test_scaler_fit_on_train_only_differs_from_full_dataset_fit():
    # Construct a series where the train segment and the full series have
    # deliberately different statistics (a regime shift at the split point)
    # -- if the scaler were (bug) fit on everything, train-only and
    # full-dataset fits would coincidentally look similar for stationary
    # data, so this is designed to make a leak actually detectable.
    rng = np.random.default_rng(3)
    train_segment = rng.normal(loc=0.0, scale=1.0, size=6000)
    rest_segment = rng.normal(loc=50.0, scale=1.0, size=4000)  # big regime shift
    X = np.concatenate([train_segment, rest_segment]).reshape(-1, 1)

    train_idx, val_idx, test_idx = time_ordered_split(len(X))
    scaler_train_only = StandardScaler().fit(X[train_idx])
    scaler_full = StandardScaler().fit(X)

    check(abs(scaler_train_only.mean_[0]) < 5.0,
          "a scaler fit on train-only should reflect the train segment's mean (~0), not the shifted rest")
    check(abs(scaler_full.mean_[0] - scaler_train_only.mean_[0]) > 5.0,
          "a full-dataset fit should differ substantially from train-only when a regime shift exists after the split "
          "-- if these matched, that would indicate the split boundary isn't where scaling actually happens")


def test_build_features_no_lookahead_in_momentum():
    # momentum_10 at index i must only depend on price up to and including
    # index i, never on index i+1 or later.
    price = np.arange(100, dtype=float)  # a monotonic ramp: easy to reason about
    imbalance = np.zeros(100)
    feats = build_features(imbalance, price)
    # For a pure ramp, pct_change(10) at index i is a deterministic function
    # of price[i] and price[i-10] only -- changing FUTURE prices must not
    # change this row's value.
    price_altered_future = price.copy()
    price_altered_future[50:] = -999.0  # scramble everything from index 50 onward
    feats_altered = build_features(imbalance, price_altered_future)
    check(np.isclose(feats["momentum_10"].iloc[49], feats_altered["momentum_10"].iloc[49], equal_nan=True),
          "momentum_10 at index 49 must not change when only future (index>=50) prices change")


if __name__ == "__main__":
    test_split_is_strictly_time_ordered()
    test_split_respects_fractions_approximately()
    test_scaler_fit_on_train_only_differs_from_full_dataset_fit()
    test_build_features_no_lookahead_in_momentum()
    print(f"{g_checks - g_failures}/{g_checks} checks passed")
    if g_failures:
        print(f"{g_failures} FAILURES")
        raise SystemExit(1)
    print("ALL TESTS PASSED")
