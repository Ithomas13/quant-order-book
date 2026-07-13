"""Agentic signal-research loop.

A LangGraph state machine that proposes smoothing-window variants of a
book-imbalance signal, backtests each against the REAL C++ matching engine
(via pybind11 — see research/engine_backtest.py), has an LLM interpret the
result, and gates promotion with a REAL statistical guardrail — never the
LLM's opinion.

Honesty notes (read before quoting this on a resume):
  - The LLM proposes which smoothing window to try next and writes a
    plain-language interpretation of each backtest. It never decides whether
    a candidate is "good" — that is a Bonferroni-corrected significance test
    on held-out data, computed in plain Python, independent of the LLM
    entirely. This is the "trust the guardrails, not the agent" principle
    from the project plan, actually implemented, not just described.
  - LLM backend priority (see research/llm_backend.py): Anthropic if
    ANTHROPIC_API_KEY is set, else a local Ollama server if one is reachable
    at OLLAMA_HOST (default http://localhost:11434), else a deterministic
    stub. Every log record's `llm_judge_mode` field says exactly which one
    produced it (`live_anthropic:<model>`, `live_ollama:<model>`, or
    `stub`/`stub_call_failed`) — never assume which backend a given run used.
  - The signal is top-of-book QUANTITY IMBALANCE (best_bid_qty vs
    best_ask_qty), read from the real, live order book while the C++ engine
    processes real trade flow — not something a plain script over the raw
    CSV could compute, since it requires an actual maintained book. The
    expensive engine replay runs ONCE per process (main(), before the
    LangGraph loop starts); each agent iteration only sweeps a cheap EMA
    smoothing window over the cached, engine-computed series
    (backtest_node) — it does not re-run the engine per iteration.
  - This is a standard, well-known microstructure signal. The agent does not
    invent alpha; it automates testing one parameter of an ordinary signal
    against a real engine, which is the honest scope of this project.

Usage:
    research/.venv/bin/python research/signal_agent.py \
        --csv data/BTCUSDT-aggTrades-2026-07-10.csv --iterations 15
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path
from typing import TypedDict

import pandas as pd

from langgraph.graph import StateGraph, END

from llm_backend import LLMBackend
from engine_backtest import run_engine_replay, backtest_engine_signal

MIN_TEST_SAMPLES = 200
HORIZON = 50  # trades ahead used to define the forward-looking label
# "Window" is now the EMA smoothing span applied to the engine-observed
# book-imbalance series (see engine_backtest.py), not a raw-trade lookback.
CANDIDATE_WINDOWS = [5, 10, 15, 20, 30, 40, 50, 75, 100, 150, 200, 300, 400, 500, 750]

COLUMNS = [
    "agg_trade_id", "price", "qty", "first_trade_id", "last_trade_id",
    "transact_time", "is_buyer_maker", "is_best_match",
]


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


class ResearchState(TypedDict):
    iteration: int
    max_iterations: int
    tried: list
    history: list
    candidate_window: int
    backtest_result: dict
    judge_rationale: str
    llm_judge_mode: str
    imbalance: object   # np.ndarray, engine-computed once in main(), reused every iteration
    price: object        # np.ndarray, same length/index as imbalance
    log_path: str
    backend: object
    llm_calls: list


def propose_node(state: ResearchState) -> dict:
    state["iteration"] += 1
    remaining = [w for w in CANDIDATE_WINDOWS if w not in state["tried"]]
    if not remaining:
        remaining = [random.randint(3, 800)]

    window = remaining[0]
    backend: LLMBackend = state["backend"]
    llm_mode = backend.mode_label

    if backend.is_live and state["history"]:
        history_summary = json.dumps(
            [{"window": h["window"], "test_hit_rate": h["test"]["hit_rate"],
              "test_p": h["test"]["p_value"], "test_n": h["test"]["n"]}
             for h in state["history"]],
        )
        prompt = (
            "You are proposing the next lookback window (an integer number of "
            "trades, between 3 and 800) to backtest for an order-flow-imbalance "
            f"signal. Windows already tried, with their out-of-sample results: "
            f"{history_summary}. Candidate windows not yet tried: {remaining}. "
            "Reply with ONLY one integer: the single most promising untried "
            "window to test next, reasoning about where the results so far "
            "suggest a real signal might live."
        )
        result = backend.complete(prompt, max_tokens=32)
        llm_mode = result.mode
        state["llm_calls"].append({"node": "propose", "iteration": state["iteration"],
                                    "mode": result.mode, "latency_ms": result.latency_ms,
                                    "prompt_chars": result.prompt_chars,
                                    "response_chars": result.response_chars})
        digits = "".join(ch for ch in result.text if ch.isdigit())
        if digits:
            parsed = int(digits)
            if parsed in remaining:
                window = parsed

    state["candidate_window"] = window
    state["tried"].append(window)
    state["llm_judge_mode"] = llm_mode
    return state


def backtest_node(state: ResearchState) -> dict:
    # Cheap: sweeps the proposed smoothing window over the already-computed,
    # engine-derived (imbalance, price) arrays. The expensive part — actually
    # replaying trades through the real C++ engine — happened once in main(),
    # not here and not per-iteration.
    result = backtest_engine_signal(state["imbalance"], state["price"],
                                     state["candidate_window"], HORIZON)
    state["backtest_result"] = result
    return state


def judge_node(state: ResearchState) -> dict:
    result = state["backtest_result"]
    test = result["test"]
    backend: LLMBackend = state["backend"]

    if backend.is_live:
        prompt = (
            "You are interpreting a quant signal backtest result. Ground your "
            "answer ONLY in these numbers, do not invent anything: "
            f"window={result['window']} trades, horizon={result['horizon']} trades, "
            f"train={result['train']}, held-out test={test}. "
            "In 2-3 sentences: is this a promising, borderline, or unpromising "
            "result, and why? Note explicitly if the sample size is too small to "
            "trust, or if train/test results diverge in a way that suggests "
            "overfitting."
        )
        llm_result = backend.complete(prompt, max_tokens=200)
        state["llm_calls"].append({"node": "judge", "iteration": state["iteration"],
                                    "mode": llm_result.mode, "latency_ms": llm_result.latency_ms,
                                    "prompt_chars": llm_result.prompt_chars,
                                    "response_chars": llm_result.response_chars})
        if llm_result.mode != "stub_call_failed" and llm_result.text:
            state["judge_rationale"] = llm_result.text
            return state
        print(f"  [judge] live call failed ({llm_result.text}), falling back to stub summary",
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


MIN_RATIONALE_CHARS = 20  # a real guardrail is trivial to satisfy with an empty/garbage string;
                           # this alone doesn't guarantee quality, but it does force *something*
                           # to exist and be logged before promotion, and blocks the failure-call
                           # sentinel ("[call_failed:...]") from silently promoting a candidate.


def guardrail_node(state: ResearchState) -> dict:
    result = state["backtest_result"]
    test = result["test"]
    economics = result["test_economics"]
    iteration = state["iteration"]
    rationale = state["judge_rationale"]

    # Gate 1 — statistical significance, Bonferroni-corrected: as more windows
    # get tried in this session, the bar tightens, defending against the
    # "factor zoo" / p-hacking failure mode of naive repeated backtesting.
    bonferroni_alpha = 0.05 / iteration
    statistically_significant = bool(
        test["n"] >= MIN_TEST_SAMPLES
        and test["p_value"] is not None
        and test["p_value"] < bonferroni_alpha
        and test["hit_rate"] is not None
        and test["hit_rate"] > 0.5
    )

    # Gate 2 — economic significance: does the edge survive a modeled
    # round-trip trading cost? A statistically real edge that a 0.1%/side
    # taker fee erases is not tradeable, and should not be promoted as if it
    # were. See research/engine_backtest.py:economic_stats.
    economically_significant = bool(economics.get("economically_significant"))

    # Gate 3 — a rationale must exist and not be a failed-call sentinel. This
    # doesn't grade rationale QUALITY (that's Phase 7's eval harness); it only
    # blocks silent promotion with no interpretation logged at all.
    has_rationale = bool(rationale) and len(rationale) >= MIN_RATIONALE_CHARS \
        and not rationale.startswith("[call_failed")

    promoted = statistically_significant and economically_significant and has_rationale

    record = {
        "iteration": iteration,
        "window": result["window"],
        "horizon": result["horizon"],
        "train": result["train"],
        "test": test,
        "test_economics": economics,
        "bonferroni_alpha": bonferroni_alpha,
        "statistically_significant": statistically_significant,
        "economically_significant": economically_significant,
        "has_rationale": has_rationale,
        "promoted": promoted,
        "llm_judge_mode": state["llm_judge_mode"],
        "judge_rationale": rationale,
        "timestamp": time.time(),
    }
    state["history"].append(record)

    with open(state["log_path"], "a") as f:
        f.write(json.dumps(record) + "\n")

    status = "PROMOTED" if promoted else "rejected"
    gates = (f"stat={statistically_significant} econ={economically_significant} "
             f"rationale={has_rationale}")
    ev = economics.get("ev_per_trade_dollars")
    ev_str = f"{ev:.4f}" if ev is not None else "n/a"
    print(f"[{iteration}/{state['max_iterations']}] window={result['window']:>4} "
          f"test_n={test['n']:>6} hit_rate={test['hit_rate']} "
          f"ev_per_trade=${ev_str} -> {status} ({gates}) [{state['llm_judge_mode']}]")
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
    print(f"Loaded {len(df)} real trades from {args.csv}")

    print("Replaying trades through the real C++ engine (once) to compute the "
          "book-imbalance feature series...")
    replay = run_engine_replay(df, seed=args.seed)
    print(f"Engine replay: {replay['n']} events, {replay['matched']} matched top-of-book "
          f"({100 * replay['matched'] / replay['n']:.1f}%), "
          f"{replay['events_per_sec']:.0f} events/sec, "
          f"{replay['elapsed_sec']:.2f}s wall time, "
          f"{replay['final_order_count']} resting orders at end.\n")

    backend = LLMBackend()
    if backend.mode_label.startswith("live_anthropic"):
        print(f"ANTHROPIC_API_KEY found — running live via {backend.mode_label}.\n")
    elif backend.mode_label.startswith("live_ollama"):
        print(f"No ANTHROPIC_API_KEY, but local Ollama is reachable — "
              f"running live via {backend.mode_label}.\n")
    else:
        print("No ANTHROPIC_API_KEY and no reachable Ollama server — running in "
              "deterministic stub mode (see docstring). Every log record's "
              "llm_judge_mode field says so.\n")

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
        "llm_judge_mode": backend.mode_label,
        "imbalance": replay["imbalance"],
        "price": replay["price"],
        "log_path": args.log,
        "backend": backend,
        "llm_calls": [],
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
    calls = final_state["llm_calls"]
    live_calls = [c for c in calls if c["mode"].startswith("live_")]
    if calls:
        total_latency = sum(c["latency_ms"] for c in calls)
        print(f"LLM calls: {len(calls)} ({len(live_calls)} live), "
              f"total latency {total_latency:.0f}ms")
    print(f"Full log: {args.log}")


if __name__ == "__main__":
    main()
