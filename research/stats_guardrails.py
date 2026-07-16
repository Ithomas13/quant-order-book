"""Autocorrelation-robust significance and deflated-Sharpe guardrails.

Why this exists: the original guardrail (research/signal_agent.py's Gate 1)
tests the hit-rate mean using a naive IID binomial z-test — variance
0.25/n. That assumption is wrong here in a specific, provable way: each
label is "does price move up over the next HORIZON=50 trades", so
consecutive test samples share up to 49 trades of overlap. Overlapping
labels are serially correlated by construction, which means the naive
test's n is an overstatement of the *effective* independent sample size,
which understates the true standard error, which makes the naive z-test
too easy to pass. This module replaces that one assumption with two
corrections, both real and both computed from the actual test data, not
asserted:

1. Newey-West (HAC) standard error for the hit-rate mean, using the actual
   HORIZON-1 overlap as the lag truncation -- not an arbitrary lag choice.
2. Deflated Sharpe Ratio (Bailey & Lopez de Prado, 2014): corrects the
   observed per-trade Sharpe for two things a single backtest silently
   ignores -- (a) selection bias from trying N candidate windows in one
   session (the more you try, the more likely one clears a bar by chance
   alone), and (b) non-normality (skew/kurtosis) of the trade PnL
   distribution, which the naive Sharpe assumes away.

Neither of these change what "profitable" means -- they change how
skeptical the test is before calling something a real edge, which is
exactly the kind of rigor a quant research guardrail is supposed to add.
"""

from __future__ import annotations

import math

import numpy as np
from scipy import stats


def newey_west_hit_rate_test(hits: np.ndarray, lags: int) -> dict:
    """HAC-robust test of whether a binary hit/miss series' mean differs from
    0.5, accounting for serial correlation up to `lags` (here: HORIZON - 1,
    the actual overlap window the labels were built with).

    hits: array of 0/1 (or bool), one entry per out-of-sample test trade.
    """
    n = len(hits)
    if n < 2:
        return {"n": n, "hit_rate": None, "se_naive": None, "se_nw": None,
                "z_naive": None, "z_nw": None, "p_naive": None, "p_nw": None,
                "lags": lags, "variance_inflation": None}

    x = hits.astype(float)
    hit_rate = float(x.mean())
    demeaned = x - hit_rate

    # gamma_0 is just the sample variance of the demeaned series.
    gamma0 = float(np.dot(demeaned, demeaned) / n)

    # Bartlett-kernel-weighted autocovariances up to `lags`, the standard
    # Newey-West long-run variance estimator.
    long_run_var = gamma0
    for k in range(1, min(lags, n - 1) + 1):
        gamma_k = float(np.dot(demeaned[k:], demeaned[:-k]) / n)
        weight = 1.0 - k / (lags + 1)
        long_run_var += 2.0 * weight * gamma_k

    long_run_var = max(long_run_var, 1e-12)  # guard against a pathological negative estimate

    se_naive = math.sqrt(0.25 / n)          # the ORIGINAL assumption (IID Bernoulli, p=0.5)
    se_nw = math.sqrt(long_run_var / n)     # the corrected, autocorrelation-robust estimate

    z_naive = (hit_rate - 0.5) / se_naive
    z_nw = (hit_rate - 0.5) / se_nw
    # scipy returns numpy scalars -- cast to native float so these survive
    # json.dumps() in the agent's plain-json logging path (approval_node)
    # without a custom encoder.
    p_naive = float(2.0 * (1.0 - stats.norm.cdf(abs(z_naive))))
    p_nw = float(2.0 * (1.0 - stats.norm.cdf(abs(z_nw))))

    return {
        "n": n,
        "hit_rate": hit_rate,
        "se_naive": se_naive,
        "se_nw": se_nw,
        "z_naive": z_naive,
        "z_nw": z_nw,
        "p_naive": p_naive,
        "p_nw": p_nw,
        "lags": lags,
        # How much wider the robust standard error is than the naive one --
        # the honest, single-number way to show autocorrelation was actually
        # present and doing something, not just a formula swapped in for show.
        "variance_inflation": (se_nw / se_naive) ** 2 if se_naive > 0 else None,
    }


def deflated_sharpe_ratio(observed_sharpe: float, n_trials: int, n_returns: int,
                           skew: float, kurtosis: float, sharpe_variance_across_trials: float) -> dict:
    """Bailey & Lopez de Prado (2014) deflated Sharpe ratio.

    Returns the probability the TRUE Sharpe ratio is positive, after
    correcting for (a) having picked the best-looking window out of
    `n_trials` candidates this session, and (b) non-normal (skewed/fat-tailed)
    trade returns, both of which inflate a naively-reported Sharpe.
    """
    if n_returns < 3 or sharpe_variance_across_trials <= 0 or n_trials < 1:
        return {"expected_max_sharpe_under_noise": None, "dsr": None, "psr_style_z": None}

    euler_mascheroni = 0.5772156649015329
    sr_std = math.sqrt(sharpe_variance_across_trials)

    # Expected maximum Sharpe ratio one would observe by chance alone after
    # trying n_trials independent candidates with the given cross-trial SR
    # variance -- this is the "selection bias" benchmark the observed Sharpe
    # must clear, not zero.
    if n_trials == 1:
        sr0 = 0.0
    else:
        # stats.norm.ppf returns numpy scalars -- cast to native float so
        # this survives json.dumps() in the agent's logging path.
        sr0 = float(sr_std * (
            (1.0 - euler_mascheroni) * stats.norm.ppf(1.0 - 1.0 / n_trials)
            + euler_mascheroni * stats.norm.ppf(1.0 - 1.0 / (n_trials * math.e))
        ))

    denom = math.sqrt(max(
        1.0 - skew * observed_sharpe + ((kurtosis - 1.0) / 4.0) * observed_sharpe ** 2,
        1e-12,
    ))
    z = float((observed_sharpe - sr0) * math.sqrt(n_returns - 1) / denom)
    dsr = float(stats.norm.cdf(z))

    return {
        "expected_max_sharpe_under_noise": sr0,
        "dsr": dsr,  # probability true Sharpe > 0 after both corrections
        "psr_style_z": z,
    }


def per_trade_pnl_series(price: np.ndarray, future_price: np.ndarray, signal_sign: np.ndarray,
                          indices: np.ndarray, round_trip_cost_dollars: float) -> np.ndarray:
    """Per-trade PnL in dollars for the deflated-Sharpe input: direction
    called by the signal times the realized move, minus the same round-trip
    cost economic_stats() already charges -- one consistent cost assumption
    used everywhere costs matter, not a second, different one invented here.
    """
    direction = signal_sign[indices].astype(float)
    move = future_price[indices] - price[indices]
    return direction * move - round_trip_cost_dollars
