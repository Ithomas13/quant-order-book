"""Agentic signal-research loop (V1).

A LangGraph state machine that proposes order-flow-imbalance (OFI) signal
variants (one parameter: lookback window), backtests each against real
Binance trade data, has an LLM interpret the result, and gates promotion with
a REAL statistical guardrail — never the LLM's opinion.

Honesty notes (read before quoting this on a resume):
  - The LLM proposes which window to try next and writes a plain-language
    interpretation of each backtest. It never decides whether a candidate is
    "good" — that is a Bonferroni-corrected significance test on held-out
    data, computed in plain Python/pandas, independent of the LLM entirely.
    This is the "trust the guardrails, not the agent" principle from the
    project plan, actually implemented, not just described.
  - If ANTHROPIC_API_KEY is not set, the propose/judge steps fall back to a
    deterministic, clearly-labeled stub (see `llm_judge_mode` in every log
    record) so the loop still runs and produces real, honest results without
    a live API call. Set ANTHROPIC_API_KEY to run it with a real LLM.
  - The backtest here is a standalone Python/pandas computation over the same
    real Binance CSV the C++ engine replays (see bench/csv_replay.hpp) — it
    does not yet call the compiled C++ engine directly. Wiring this through
    pybind11 so the agent backtests against the actual matching engine is
    Phase 4 in the project plan (references/quant-project-plan.md), not yet
    done. Don't describe this V1 as "backtested against the C++ engine."
  - This signal is a standard, well-known microstructure signal (order-flow
    imbalance). The agent does not invent alpha; it automates testing one
    parameter of an ordinary signal, which is the honest scope of this V1.

Usage:
    research/.venv/bin/python research/signal_agent.py \
        --csv data/BTCUSDT-aggTrades-2026-07-10.csv --iterations 15
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
import time
from pathlib import Path
from typing import TypedDict

import pandas as pd

from langgraph.graph import StateGraph, END

MIN_TEST_SAMPLES = 200
HORIZON = 50  # trades ahead used to define the forward-looking label
CANDIDATE_WINDOWS = [5, 10, 15, 20, 30, 40, 50, 75, 100, 150, 200, 300, 400, 500, 750]

COLUMNS = [
    "agg_trade_id", "price", "qty", "first_trade_id", "last_trade_id",
    "transact_time", "is_buyer_maker", "is_best_match",
]


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def load_trades(csv_path: str) -> pd.DataFrame:
    """Loads raw aggTrades and collapses same-timestamp bursts.

    ~42% of rows in a real day of BTCUSDT aggTrades share the EXACT same
    microsecond transact_time as the previous row (verified on this dataset)
    — a single aggressive order sweeping several resting price levels prints
    as multiple consecutive rows. Treating those as independent observations
    creates severe artificial autocorrelation: an early V1 run of this signal
    showed a 70%+ out-of-sample hit rate, which is far above any published
    microstructure OFI result (52-58% is typical) and turned out to be this
    burst-clustering artifact, not a real edge. Collapsing same-timestamp runs
    into one aggregated event (summed qty, last fill price, same side) fixes
    it at the data layer rather than papering over it with a fancier test.
    """
    df = pd.read_csv(csv_path, header=None, names=COLUMNS)
    df["is_buyer_maker"] = df["is_buyer_maker"].astype(str).str.lower().isin(["true", "1"])

    run_id = (df["transact_time"] != df["transact_time"].shift()).cumsum()
    agg = df.groupby(run_id).agg(
        transact_time=("transact_time", "first"),
        price=("price", "last"),
        qty=("qty", "sum"),
        is_buyer_maker=("is_buyer_maker", "first"),
    ).reset_index(drop=True)

    collapsed = len(df) - len(agg)
    print(f"Collapsed {collapsed} same-timestamp burst rows out of {len(df)} "
          f"({100 * collapsed / len(df):.1f}%) into {len(agg)} independent trade events.")
    return agg


def hit_rate_stats(signal_sign, future_sign, indices) -> dict:
    if len(indices) == 0:
        return {"n": 0, "hit_rate": None, "z": None, "p_value": None}
    hits = int((signal_sign[indices] == future_sign[indices]).sum())
    n = int(len(indices))
    hr = hits / n
    z = (hr - 0.5) / math.sqrt(0.25 / n)
    p = 2.0 * (1.0 - norm_cdf(abs(z)))
    return {"n": n, "hits": hits, "hit_rate": hr, "z": z, "p_value": p}


def backtest_ofi(df: pd.DataFrame, window: int, horizon: int = HORIZON) -> dict:
    """Order-flow-imbalance signal: rolling sum of signed trade size over the
    past `window` trades. Predicts the sign of the price move `horizon`
    trades later. Chronological 70/30 train/test split — the guardrail only
    ever looks at the test (held-out, out-of-sample) statistics.
    """
    direction = df["is_buyer_maker"].map(lambda maker: -1.0 if maker else 1.0).to_numpy()
    signed_qty = direction * df["qty"].to_numpy()
    ofi = pd.Series(signed_qty).rolling(window=window, min_periods=window).sum().to_numpy()

    price = df["price"].to_numpy()
    n = len(df)
    future_price = pd.Series([float("nan")] * n)
    if n > horizon:
        future_price.iloc[: n - horizon] = price[horizon:]
    future_price = future_price.to_numpy()

    future_sign = pd.Series(future_price - price).apply(
        lambda v: 0 if pd.isna(v) else (1 if v > 0 else (-1 if v < 0 else 0))
    ).to_numpy()
    signal_sign = pd.Series(ofi).apply(
        lambda v: 0 if pd.isna(v) else (1 if v > 0 else (-1 if v < 0 else 0))
    ).to_numpy()

    valid = (~pd.isna(ofi)) & (~pd.isna(future_price)) & (signal_sign != 0) & (future_sign != 0)
    idx = valid.nonzero()[0]
    split = int(len(idx) * 0.7)
    train_idx, test_idx = idx[:split], idx[split:]

    return {
        "window": window,
        "horizon": horizon,
        "train": hit_rate_stats(signal_sign, future_sign, train_idx),
        "test": hit_rate_stats(signal_sign, future_sign, test_idx),
    }


class ResearchState(TypedDict):
    iteration: int
    max_iterations: int
    tried: list
    history: list
    candidate_window: int
    backtest_result: dict
    judge_rationale: str
    llm_judge_mode: str
    df: object
    log_path: str
    client: object


def propose_node(state: ResearchState) -> dict:
    state["iteration"] += 1
    remaining = [w for w in CANDIDATE_WINDOWS if w not in state["tried"]]
    if not remaining:
        remaining = [random.randint(3, 800)]

    window = remaining[0]
    llm_mode = "stub_no_api_key"
    client = state.get("client")
    if client is not None and state["history"]:
        try:
            history_summary = json.dumps(
                [{"window": h["window"], "test_hit_rate": h["test"]["hit_rate"],
                  "test_p": h["test"]["p_value"], "test_n": h["test"]["n"]}
                 for h in state["history"]],
            )
            msg = client.messages.create(
                model="claude-haiku-4-5-20251001",
                max_tokens=64,
                messages=[{
                    "role": "user",
                    "content": (
                        "You are proposing the next lookback window (an integer number of "
                        "trades, between 3 and 800) to backtest for an order-flow-imbalance "
                        f"signal. Windows already tried, with their out-of-sample results: "
                        f"{history_summary}. Candidate windows not yet tried: {remaining}. "
                        "Reply with ONLY one integer: the single most promising untried "
                        "window to test next, reasoning about where the results so far "
                        "suggest a real signal might live."
                    ),
                }],
            )
            text = msg.content[0].text.strip()
            parsed = int("".join(ch for ch in text if ch.isdigit() or ch == "-"))
            if parsed in remaining:
                window = parsed
                llm_mode = "live_anthropic"
        except Exception as exc:  # never let a flaky API call break the research loop
            print(f"  [propose] LLM call failed, falling back to deterministic pick: {exc}",
                  file=sys.stderr)

    state["candidate_window"] = window
    state["tried"].append(window)
    state["llm_judge_mode"] = llm_mode
    return state


def backtest_node(state: ResearchState) -> dict:
    result = backtest_ofi(state["df"], state["candidate_window"])
    state["backtest_result"] = result
    return state


def judge_node(state: ResearchState) -> dict:
    result = state["backtest_result"]
    test = result["test"]
    client = state.get("client")

    if client is not None:
        try:
            msg = client.messages.create(
                model="claude-haiku-4-5-20251001",
                max_tokens=200,
                messages=[{
                    "role": "user",
                    "content": (
                        "You are interpreting a quant signal backtest result. Ground your "
                        "answer ONLY in these numbers, do not invent anything: "
                        f"window={result['window']} trades, horizon={result['horizon']} trades, "
                        f"train={result['train']}, held-out test={test}. "
                        "In 2-3 sentences: is this a promising, borderline, or unpromising "
                        "result, and why? Note explicitly if the sample size is too small to "
                        "trust, or if train/test results diverge in a way that suggests "
                        "overfitting."
                    ),
                }],
            )
            state["judge_rationale"] = msg.content[0].text.strip()
            return state
        except Exception as exc:
            print(f"  [judge] LLM call failed, falling back to deterministic summary: {exc}",
                  file=sys.stderr)

    n = test["n"]
    hr = test["hit_rate"]
    p = test["p_value"]
    if n < MIN_TEST_SAMPLES:
        rationale = f"[stub] Only {n} out-of-sample samples (< {MIN_TEST_SAMPLES}) — too few to trust."
    elif hr is None or p is None:
        rationale = "[stub] No valid out-of-sample predictions for this window."
    else:
        rationale = (f"[stub] Held-out hit rate {hr:.1%} on {n} samples, p={p:.4f} "
                      f"vs 50% chance baseline.")
    state["judge_rationale"] = rationale
    return state


def guardrail_node(state: ResearchState) -> dict:
    result = state["backtest_result"]
    test = result["test"]
    iteration = state["iteration"]

    # Bonferroni multiple-testing correction: as more windows get tried in this
    # session, the significance bar tightens, directly defending against the
    # "factor zoo" / p-hacking failure mode of naive repeated backtesting.
    bonferroni_alpha = 0.05 / iteration
    promoted = bool(
        test["n"] >= MIN_TEST_SAMPLES
        and test["p_value"] is not None
        and test["p_value"] < bonferroni_alpha
        and test["hit_rate"] is not None
        and test["hit_rate"] > 0.5
    )

    record = {
        "iteration": iteration,
        "window": result["window"],
        "horizon": result["horizon"],
        "train": result["train"],
        "test": test,
        "bonferroni_alpha": bonferroni_alpha,
        "promoted": promoted,
        "llm_judge_mode": state["llm_judge_mode"],
        "judge_rationale": state["judge_rationale"],
        "timestamp": time.time(),
    }
    state["history"].append(record)

    with open(state["log_path"], "a") as f:
        f.write(json.dumps(record) + "\n")

    status = "PROMOTED" if promoted else "rejected"
    print(f"[{iteration}/{state['max_iterations']}] window={result['window']:>4} "
          f"test_n={test['n']:>6} hit_rate={test['hit_rate']} "
          f"p={test['p_value']} alpha={bonferroni_alpha:.5f} -> {status} "
          f"({state['llm_judge_mode']})")
    return state


def route(state: ResearchState) -> str:
    return "propose" if state["iteration"] < state["max_iterations"] else END


def build_graph():
    graph = StateGraph(ResearchState)
    graph.add_node("propose", propose_node)
    graph.add_node("backtest", backtest_node)
    graph.add_node("judge", judge_node)
    graph.add_node("guardrail", guardrail_node)
    graph.set_entry_point("propose")
    graph.add_edge("propose", "backtest")
    graph.add_edge("backtest", "judge")
    graph.add_edge("judge", "guardrail")
    graph.add_conditional_edges("guardrail", route, {"propose": "propose", END: END})
    return graph.compile()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", required=True)
    parser.add_argument("--iterations", type=int, default=15)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--log", default="research/research_log.jsonl")
    args = parser.parse_args()

    random.seed(args.seed)
    df = load_trades(args.csv)
    print(f"Loaded {len(df)} real trades from {args.csv}\n")

    client = None
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if api_key:
        try:
            import anthropic
            client = anthropic.Anthropic(api_key=api_key)
            print("ANTHROPIC_API_KEY found — running with a live LLM for propose/judge steps.\n")
        except Exception as exc:
            print(f"Anthropic client init failed ({exc}); running in stub mode.\n", file=sys.stderr)
    else:
        print("No ANTHROPIC_API_KEY set — running in deterministic stub mode "
              "(see docstring). Every log record's llm_judge_mode field says so.\n")

    Path(args.log).parent.mkdir(parents=True, exist_ok=True)
    Path(args.log).write_text("")  # fresh log each run, for reproducibility

    app = build_graph()
    initial_state: ResearchState = {
        "iteration": 0,
        "max_iterations": args.iterations,
        "tried": [],
        "history": [],
        "candidate_window": 0,
        "backtest_result": {},
        "judge_rationale": "",
        "llm_judge_mode": "stub_no_api_key",
        "df": df,
        "log_path": args.log,
        "client": client,
    }
    final_state = app.invoke(initial_state, config={"recursion_limit": args.iterations * 6 + 10})

    history = final_state["history"]
    promoted = [h for h in history if h["promoted"]]
    print(f"\n{len(history)} candidate windows tested, {len(promoted)} promoted "
          f"(passed the Bonferroni-corrected out-of-sample guardrail).")
    if promoted:
        best = max(promoted, key=lambda h: h["test"]["hit_rate"])
        print(f"Best promoted candidate: window={best['window']}, "
              f"test hit_rate={best['test']['hit_rate']:.4f} on {best['test']['n']} samples, "
              f"p={best['test']['p_value']:.6f}")
    print(f"Full log: {args.log}")


if __name__ == "__main__":
    main()
