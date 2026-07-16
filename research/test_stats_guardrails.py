"""Correctness checks for stats_guardrails.py against known synthetic cases —
the actual failure mode being guarded against (autocorrelation making a
backtest look more significant than it is) only shows up if the estimator
behaves correctly on data where we already know the right answer.
"""

from __future__ import annotations

import numpy as np

from stats_guardrails import deflated_sharpe_ratio, newey_west_hit_rate_test

g_checks = 0
g_failures = 0


def check(cond: bool, msg: str) -> None:
    global g_checks, g_failures
    g_checks += 1
    if not cond:
        g_failures += 1
        print(f"FAIL: {msg}")


def test_nw_matches_naive_on_iid_data():
    # Independent coin flips: no serial correlation, so the NW-robust SE
    # should sit close to the naive IID SE (variance inflation near 1.0).
    rng = np.random.default_rng(7)
    hits = (rng.random(20_000) < 0.52).astype(float)
    result = newey_west_hit_rate_test(hits, lags=49)
    check(result["variance_inflation"] is not None, "variance_inflation should be computed")
    check(0.7 < result["variance_inflation"] < 1.4,
          f"IID data should show inflation near 1.0, got {result['variance_inflation']:.3f}")


def test_nw_detects_autocorrelation():
    # Construct data with real overlap-induced autocorrelation: a slow
    # underlying random walk, thresholded -- adjacent labels share most of
    # their signal, exactly like HORIZON-overlapping trade labels do. The
    # robust SE must come out meaningfully larger than the naive one here.
    rng = np.random.default_rng(11)
    n = 20_000
    walk = np.cumsum(rng.normal(0, 1, n))
    smoothed = np.convolve(walk, np.ones(50) / 50, mode="same")
    # Threshold below the median (not at it) so the resulting hit rate is
    # pulled away from exactly 0.5 -- otherwise both z-scores are trivially
    # 0 regardless of autocorrelation and the p-values can't be compared.
    hits = (smoothed > np.percentile(smoothed, 45)).astype(float)
    result = newey_west_hit_rate_test(hits, lags=49)
    check(result["variance_inflation"] > 3.0,
          f"autocorrelated data should show clear inflation, got {result['variance_inflation']:.3f}")
    check(result["p_nw"] > result["p_naive"],
          "robust p-value should be less significant (larger) than the naive p-value here")


def test_dsr_single_trial_reduces_to_zero_benchmark():
    # With exactly 1 trial, there's no selection bias to correct for, so the
    # "expected max Sharpe under noise" benchmark should be exactly 0.
    result = deflated_sharpe_ratio(observed_sharpe=0.5, n_trials=1, n_returns=500,
                                     skew=0.0, kurtosis=3.0, sharpe_variance_across_trials=0.01)
    check(result["expected_max_sharpe_under_noise"] == 0.0,
          "n_trials=1 should have zero selection-bias benchmark")
    check(result["dsr"] is not None and result["dsr"] > 0.5,
          "a genuinely positive Sharpe with no multiple-testing penalty should show DSR > 0.5")


def test_dsr_more_trials_raises_the_bar():
    # Same observed Sharpe, more trials tried -> the noise benchmark rises,
    # so DSR must be lower (harder to clear) with more trials, all else equal.
    low_trials = deflated_sharpe_ratio(observed_sharpe=0.3, n_trials=2, n_returns=500,
                                        skew=0.0, kurtosis=3.0, sharpe_variance_across_trials=0.05)
    high_trials = deflated_sharpe_ratio(observed_sharpe=0.3, n_trials=15, n_returns=500,
                                         skew=0.0, kurtosis=3.0, sharpe_variance_across_trials=0.05)
    check(high_trials["expected_max_sharpe_under_noise"] > low_trials["expected_max_sharpe_under_noise"],
          "more trials should raise the noise benchmark")
    check(high_trials["dsr"] < low_trials["dsr"],
          "same observed Sharpe should look less significant after more trials")


if __name__ == "__main__":
    test_nw_matches_naive_on_iid_data()
    test_nw_detects_autocorrelation()
    test_dsr_single_trial_reduces_to_zero_benchmark()
    test_dsr_more_trials_raises_the_bar()
    print(f"{g_checks - g_failures}/{g_checks} checks passed")
    if g_failures:
        print(f"{g_failures} FAILURES")
        raise SystemExit(1)
    print("ALL TESTS PASSED")
