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

import numpy as np
import pandas as pd
from scipy import stats as scipy_stats

from langgraph.graph import StateGraph, END
from langgraph.types import interrupt, Command
from langgraph.checkpoint.memory import MemorySaver

from llm_backend import LLMBackend
from engine_backtest import run_engine_replay, backtest_engine_signal
from schemas import parse_signal_proposal, parse_judge_verdict
from stats_guardrails import deflated_sharpe_ratio, newey_west_hit_rate_test
from tracing import Tracer, summarize_trace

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
    """Checkpointed by MemorySaver on every node transition (required for
    interrupt()/Command(resume=...) to work) — every field here MUST be
    msgpack-serializable. Large arrays and live objects (the LLM backend, the
    engine-computed feature series) deliberately do NOT live here; they're
    captured by closure in a RuntimeContext instead (see build_graph)."""
    iteration: int
    max_iterations: int
    tried: list
    history: list
    candidate_window: int
    proposal_reasoning: str
    backtest_result: dict
    gate_result: dict
    judge_rationale: str
    llm_judge_mode: str
    log_path: str
    llm_calls: list


class RuntimeContext:
    """Non-serialized, closure-captured context shared across node calls
    within one process — deliberately kept OUT of ResearchState."""

    def __init__(self, imbalance, price, backend: LLMBackend, tracer=None):
        self.imbalance = imbalance
        self.price = price
        self.backend = backend
        self.tracer = tracer


def traced(name: str, runtime: RuntimeContext):
    """Wraps a node function so every call becomes one committed trace span.
    A no-op passthrough when runtime.tracer is None (e.g. in tests that don't
    care about tracing) rather than forcing every caller to set one up."""
    def decorator(fn):
        def wrapped(state):
            if runtime.tracer is None:
                return fn(state)
            with runtime.tracer.span(name, iteration=state.get("iteration")):
                return fn(state)
        return wrapped
    return decorator


def make_propose_node(runtime: RuntimeContext):
    def propose_node(state: ResearchState) -> dict:
        state["iteration"] += 1
        remaining = [w for w in CANDIDATE_WINDOWS if w not in state["tried"]]
        if not remaining:
            remaining = [random.randint(3, 800)]

        window = remaining[0]
        proposal_reasoning = "[deterministic] next untried candidate window"
        backend = runtime.backend
        llm_mode = backend.mode_label

        if backend.is_live and state["history"]:
            history_summary = json.dumps(
                [{"window": h["window"], "test_hit_rate": h["test"]["hit_rate"],
                  "test_p": h["test"]["p_value"], "test_n": h["test"]["n"]}
                 for h in state["history"]],
            )
            prompt = (
                "You are proposing the next EMA smoothing window (an integer, 3-800) "
                "to backtest for a book-imbalance signal. Windows already tried, with "
                f"their out-of-sample results: {history_summary}. Candidate windows "
                f"not yet tried: {remaining}. "
                "Respond with ONLY a JSON object matching this exact schema, no other "
                'text: {"window": <int, must be one of the not-yet-tried candidates>, '
                '"reasoning": "<one sentence, grounded in the results above>"}'
            )
            result = backend.complete(prompt, max_tokens=120)
            llm_mode = result.mode
            state["llm_calls"].append({"node": "propose", "iteration": state["iteration"],
                                        "mode": result.mode, "latency_ms": result.latency_ms,
                                        "prompt_chars": result.prompt_chars,
                                        "response_chars": result.response_chars})
            proposal = parse_signal_proposal(result.text)
            if proposal is not None and proposal.window in remaining:
                window = proposal.window
                proposal_reasoning = proposal.reasoning
            elif proposal is not None:
                proposal_reasoning = (f"[schema-valid but window {proposal.window} wasn't in "
                                       f"the untried set; used deterministic fallback instead]")
            else:
                proposal_reasoning = ("[LLM response failed schema validation; used "
                                       "deterministic fallback]")

        state["candidate_window"] = window
        state["proposal_reasoning"] = proposal_reasoning
        state["tried"].append(window)
        state["llm_judge_mode"] = llm_mode
        return state
    return propose_node


def make_backtest_node(runtime: RuntimeContext):
    def backtest_node(state: ResearchState) -> dict:
        # Cheap: sweeps the proposed smoothing window over the already-computed,
        # engine-derived (imbalance, price) arrays. The expensive part —
        # actually replaying trades through the real C++ engine — happened
        # once in main(), not here and not per-iteration.
        result = backtest_engine_signal(runtime.imbalance, runtime.price,
                                         state["candidate_window"], HORIZON)

        # test_hits/test_pnl are raw per-trade numpy arrays -- fine to use
        # HERE, but must not be stored in ResearchState (checkpointed via
        # msgpack on every node transition; large arrays don't belong there,
        # per the ResearchState docstring). Compute the scalar
        # autocorrelation-robust and Sharpe-moment summaries now, while the
        # arrays are still in scope, then discard the arrays before the
        # result is assigned to state.
        test_hits = result.pop("test_hits")
        pnl = result.pop("test_pnl")

        result["newey_west"] = newey_west_hit_rate_test(test_hits, lags=HORIZON - 1)
        if len(pnl) >= 30 and float(np.std(pnl)) > 0:
            result["sharpe"] = float(np.mean(pnl) / np.std(pnl))
            result["sharpe_skew"] = float(scipy_stats.skew(pnl))
            result["sharpe_kurtosis"] = float(scipy_stats.kurtosis(pnl, fisher=False))
        else:
            result["sharpe"], result["sharpe_skew"], result["sharpe_kurtosis"] = 0.0, 0.0, 3.0
        result["sharpe_n_returns"] = int(len(pnl))

        state["backtest_result"] = result
        return state
    return backtest_node


def build_judge_prompt(result: dict) -> str:
    test = result["test"]
    econ = result["test_economics"]
    return (
        "You are interpreting a quant signal backtest result. Ground your "
        "answer ONLY in these numbers, do not invent anything: "
        f"window={result['window']} trades, horizon={result['horizon']} trades, "
        f"train={result['train']}, held-out test={test}, "
        f"economics after modeled trading cost={econ}. "
        "Respond with ONLY a JSON object matching this exact schema, no other "
        'text: {"assessment": "promising" | "borderline" | "unpromising", '
        '"rationale": "<2-3 sentences, note explicitly if the sample size is '
        "too small to trust, if train/test results diverge (overfitting), or "
        'if the economic result reverses the statistical one>", '
        '"sample_size_concern": true | false}'
    )


def call_judge(backend: LLMBackend, result: dict):
    """Shared by the live agent (judge_node) and the eval harness
    (eval_judge.py) so both exercise IDENTICAL prompt-construction and
    parsing logic — an eval that scores a different code path than
    production isn't testing production."""
    if not backend.is_live:
        return None, None
    prompt = build_judge_prompt(result)
    llm_result = backend.complete(prompt, max_tokens=300)
    verdict = parse_judge_verdict(llm_result.text)
    return verdict, llm_result


def make_judge_node(runtime: RuntimeContext):
    def judge_node(state: ResearchState) -> dict:
        result = state["backtest_result"]
        test = result["test"]
        econ = result["test_economics"]
        backend = runtime.backend

        verdict, llm_result = call_judge(backend, result)
        if llm_result is not None:
            state["llm_calls"].append({"node": "judge", "iteration": state["iteration"],
                                        "mode": llm_result.mode, "latency_ms": llm_result.latency_ms,
                                        "prompt_chars": llm_result.prompt_chars,
                                        "response_chars": llm_result.response_chars})
            if verdict is not None:
                state["judge_rationale"] = f"[{verdict.assessment}] {verdict.rationale}"
                return state
            if llm_result.mode == "stub_call_failed":
                print(f"  [judge] live call failed ({llm_result.text}), falling back to stub",
                      file=sys.stderr)
            else:
                print("  [judge] LLM response failed schema validation, falling back to stub",
                      file=sys.stderr)

        n = test["n"]
        hr = test["hit_rate"]
        p = test["p_value"]
        if n < MIN_TEST_SAMPLES:
            rationale = (f"[stub] Only {n} out-of-sample samples (< {MIN_TEST_SAMPLES}) — "
                         "too few to trust.")
        elif hr is None or p is None:
            rationale = "[stub] No valid out-of-sample predictions for this window."
        else:
            ev = econ.get("ev_per_trade_dollars")
            ev_str = f", EV/trade after cost=${ev:.2f}" if ev is not None else ""
            rationale = (f"[stub] Held-out hit rate {hr:.1%} on {n} samples, p={p:.4f} "
                          f"vs 50% chance baseline{ev_str}.")
        state["judge_rationale"] = rationale
        return state
    return judge_node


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

    # Gate 1 — statistical significance, Bonferroni-corrected AND
    # autocorrelation-robust (Newey-West). The naive z-test assumes IID
    # Bernoulli outcomes with variance 0.25/n, but the labels here overlap by
    # HORIZON-1=49 trades (each label asks "did price move over the next 50
    # trades"), so consecutive test samples are serially correlated by
    # construction — the naive test's effective n is smaller than it looks,
    # which understates the true standard error and makes the test too easy
    # to pass. Gate on the Newey-West-corrected p-value instead of the naive
    # one; both are still logged for transparency (see stats_guardrails.py).
    bonferroni_alpha = 0.05 / iteration
    nw = result["newey_west"]  # precomputed in backtest_node, while the raw arrays were in scope
    statistically_significant = bool(
        test["n"] >= MIN_TEST_SAMPLES
        and nw["p_nw"] is not None
        and nw["p_nw"] < bonferroni_alpha
        and test["hit_rate"] is not None
        and test["hit_rate"] > 0.5
    )

    # Gate 1b — deflated Sharpe ratio (Bailey & Lopez de Prado, 2014):
    # corrects the observed per-trade Sharpe for (a) the selection bias of
    # having tried `iteration` candidate windows this session (the more you
    # try, the likelier one clears a bar by chance) and (b) non-normal
    # (skewed/fat-tailed) trade PnL, which a naive Sharpe assumes away.
    # Requires the Sharpe variance ACROSS trials tried so far; with fewer
    # than 2 prior trials there isn't enough history for that variance, so a
    # conservative fallback (std=0.05) is used rather than skipping the gate.
    observed_sharpe = result["sharpe"]
    skew = result["sharpe_skew"]
    kurt = result["sharpe_kurtosis"]
    n_returns = result["sharpe_n_returns"]
    prior_sharpes = [h["sharpe"] for h in state["history"] if h.get("sharpe") is not None]
    all_sharpes = prior_sharpes + [observed_sharpe]
    sharpe_var = float(np.var(all_sharpes)) if len(all_sharpes) >= 2 else 0.05 ** 2
    dsr_result = deflated_sharpe_ratio(
        observed_sharpe=observed_sharpe, n_trials=iteration, n_returns=n_returns,
        skew=skew, kurtosis=kurt, sharpe_variance_across_trials=sharpe_var,
    )
    # DSR > 0.95: 95% probability the true Sharpe is positive after both
    # corrections above -- the standard convention in the DSR literature.
    deflated_sharpe_significant = bool(dsr_result["dsr"] is not None and dsr_result["dsr"] > 0.95)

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

    # Auto-eligible = every code-computed gate passed. This is NOT the final
    # promotion decision — that requires human sign-off in approval_node.
    auto_eligible = (statistically_significant and deflated_sharpe_significant
                      and economically_significant and has_rationale)

    state["gate_result"] = {
        "iteration": iteration,
        "window": result["window"],
        "proposal_reasoning": state["proposal_reasoning"],
        "horizon": result["horizon"],
        "train": result["train"],
        "test": test,
        "test_economics": economics,
        "newey_west": nw,
        "sharpe": observed_sharpe,
        "sharpe_skew": skew,
        "sharpe_kurtosis": kurt,
        "deflated_sharpe": dsr_result,
        "deflated_sharpe_significant": deflated_sharpe_significant,
        "bonferroni_alpha": bonferroni_alpha,
        "statistically_significant": statistically_significant,
        "economically_significant": economically_significant,
        "has_rationale": has_rationale,
        "auto_eligible": auto_eligible,
        "llm_judge_mode": state["llm_judge_mode"],
        "judge_rationale": rationale,
    }
    return state


def approval_node(state: ResearchState) -> dict:
    """Real human-in-the-loop gate (LangGraph `interrupt`), not a CLI hack.

    If a candidate cleared every automated gate in guardrail_node, execution
    PAUSES here via `interrupt()` and the graph state is checkpointed. The
    driving loop in main() detects the pause, obtains an approval decision
    (interactively, or via --auto-approve for scripted/CI runs — see main()),
    and resumes the graph with that decision via `Command(resume=...)`. Only
    then does `interrupt()` return and this function continue. A candidate
    that fails the automated gates never reaches this pause at all — the
    human is only asked to review candidates that already survived the code
    guardrails, mirroring how the "trust the guardrails, not the agent"
    principle also applies to the human reviewer: the code narrows the field,
    a person makes the final call, only on real candidates.
    """
    gate = state["gate_result"]
    iteration = gate["iteration"]

    if not gate["auto_eligible"]:
        decision = {"approved": False, "reviewer": "n/a (did not clear automated gates)"}
    else:
        decision = interrupt({
            "action": "approve_signal_promotion",
            "window": gate["window"],
            "test": gate["test"],
            "test_economics": gate["test_economics"],
            "judge_rationale": gate["judge_rationale"],
        })

    promoted = bool(gate["auto_eligible"] and decision.get("approved"))

    record = {**gate, "promoted": promoted, "human_decision": decision, "timestamp": time.time()}
    state["history"].append(record)

    with open(state["log_path"], "a") as f:
        f.write(json.dumps(record) + "\n")

    status = "PROMOTED" if promoted else ("awaiting/rejected by human" if gate["auto_eligible"]
                                           else "rejected")
    gates = (f"stat={gate['statistically_significant']} econ={gate['economically_significant']} "
             f"rationale={gate['has_rationale']}")
    ev = gate["test_economics"].get("ev_per_trade_dollars")
    ev_str = f"{ev:.4f}" if ev is not None else "n/a"
    print(f"[{iteration}/{state['max_iterations']}] window={gate['window']:>4} "
          f"test_n={gate['test']['n']:>6} hit_rate={gate['test']['hit_rate']} "
          f"ev_per_trade=${ev_str} -> {status} ({gates}) [{gate['llm_judge_mode']}]")
    return state


def route(state: ResearchState) -> str:
    return "propose" if state["iteration"] < state["max_iterations"] else END


def build_graph(runtime: RuntimeContext):
    graph = StateGraph(ResearchState)
    graph.add_node("propose", traced("propose", runtime)(make_propose_node(runtime)))
    graph.add_node("backtest", traced("backtest", runtime)(make_backtest_node(runtime)))
    graph.add_node("judge", traced("judge", runtime)(make_judge_node(runtime)))
    graph.add_node("guardrail", traced("guardrail", runtime)(guardrail_node))
    graph.add_node("approval", traced("approval", runtime)(approval_node))
    graph.set_entry_point("propose")
    graph.add_edge("propose", "backtest")
    graph.add_edge("backtest", "judge")
    graph.add_edge("judge", "guardrail")
    graph.add_edge("guardrail", "approval")
    graph.add_conditional_edges("approval", route, {"propose": "propose", END: END})
    # A checkpointer is required for interrupt()/Command(resume=...) to work —
    # it's what lets the graph pause mid-run and resume later with new input.
    return graph.compile(checkpointer=MemorySaver())


def resolve_approval(request: dict, auto_approve: bool) -> dict:
    """Resolves one human-in-the-loop interrupt payload into a decision dict.

    Three paths, in priority order:
      1. --auto-approve was passed: approve, tagged so the log never confuses
         this with a real human's judgment.
      2. Interactive terminal (stdin is a TTY) and no --auto-approve: actually
         ask, and wait for a real y/n answer.
      3. Non-interactive and no --auto-approve: reject by default. Silently
         approving a signal promotion in an unattended batch job is exactly
         the failure mode human-in-the-loop exists to prevent.
    """
    print(f"\n=== HUMAN APPROVAL REQUESTED ===\n"
          f"window={request['window']}  hit_rate={request['test']['hit_rate']}  "
          f"n={request['test']['n']}\n"
          f"EV/trade after cost=${request['test_economics'].get('ev_per_trade_dollars')}\n"
          f"judge rationale: {request['judge_rationale']}\n")

    if auto_approve:
        print("--auto-approve set: approving.\n")
        return {"approved": True, "reviewer": "auto_approve_flag"}

    if sys.stdin.isatty():
        answer = input("Approve promotion? [y/N]: ").strip().lower()
        approved = answer in ("y", "yes")
        return {"approved": approved, "reviewer": "interactive_human"}

    print("Non-interactive session and no --auto-approve: rejecting by default "
          "(safe default, see resolve_approval docstring).\n")
    return {"approved": False, "reviewer": "non_interactive_default_reject"}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", required=True)
    parser.add_argument("--iterations", type=int, default=15)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--log", default="research/research_log.jsonl")
    parser.add_argument("--trace", default="research/trace_log.jsonl",
                         help="Path for the committed span trace (see research/tracing.py). "
                              "Overwritten fresh each run.")
    parser.add_argument("--auto-approve", action="store_true",
                         help="Auto-approve any candidate that clears the automated gates, "
                              "for scripted/CI runs. Without this flag: prompts interactively "
                              "if stdin is a TTY, otherwise defaults to reject (safe default — "
                              "never silently approves a promotion in an unattended run).")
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
    Path(args.trace).parent.mkdir(parents=True, exist_ok=True)
    Path(args.trace).write_text("")  # fresh trace each run, for reproducibility

    tracer = Tracer(args.trace)
    runtime = RuntimeContext(imbalance=replay["imbalance"], price=replay["price"],
                              backend=backend, tracer=tracer)
    app = build_graph(runtime)
    initial_state: ResearchState = {
        "iteration": 0,
        "max_iterations": args.iterations,
        "tried": [],
        "history": [],
        "candidate_window": 0,
        "proposal_reasoning": "",
        "backtest_result": {},
        "gate_result": {},
        "judge_rationale": "",
        "llm_judge_mode": backend.mode_label,
        "log_path": args.log,
        "llm_calls": [],
    }
    thread_config = {"recursion_limit": args.iterations * 6 + 10,
                      "configurable": {"thread_id": f"signal-agent-{int(time.time())}"}}

    payload = initial_state
    final_state = None
    while True:
        result = app.invoke(payload, config=thread_config)
        pending_interrupts = result.get("__interrupt__")
        if not pending_interrupts:
            final_state = result
            break

        approval_request = pending_interrupts[0].value
        decision = resolve_approval(approval_request, auto_approve=args.auto_approve)
        payload = Command(resume=decision)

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

    tracer.close()
    trace_summary = summarize_trace(args.trace)
    print(f"\nTrace summary ({trace_summary['total_spans']} spans, "
          f"{args.trace}):")
    for name, stats in sorted(trace_summary["by_span_name"].items(),
                               key=lambda kv: -kv[1]["total_ms"]):
        print(f"  {name:<12} count={stats['count']:>3} total={stats['total_ms']:>8.1f}ms "
              f"mean={stats['mean_ms']:>7.1f}ms max={stats['max_ms']:>7.1f}ms")


if __name__ == "__main__":
    main()
