"""LLM eval harness for the judge step (Phase 7).

This is the single highest-signal piece of evidence that the judge is doing
real, grounded interpretation rather than pattern-matching or hallucinating:
a fixed golden dataset of backtest results with a HUMAN-DECIDED expected
verdict for each, run through the exact same prompt-construction and parsing
code path the live agent uses (research/signal_agent.py:call_judge — not a
reimplementation), scored, and reported as a pass rate. Regression-testable:
rerun this after any prompt change or model swap and compare the pass rate.

This does not replace the code guardrails (guardrail_node still makes the
real promotion decision independent of the judge, per "trust the guardrails,
not the agent"). It answers a different, real question: is the judge's
NATURAL-LANGUAGE INTERPRETATION trustworthy enough to show a human reviewer
before they approve/reject at the HITL gate? A judge that mischaracterizes
sample size (see README Honesty Notes — llama3.1:8b once called 132,266
samples "relatively small") is a judge whose rationale a reviewer should
double-check, not blindly trust — this harness quantifies how often that
happens.

Run: research/.venv/bin/python research/eval_judge.py
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from llm_backend import LLMBackend
from signal_agent import call_judge

# Golden dataset: hand-constructed backtest results spanning the cases a
# judge needs to get right. Each case's "expected" fields were decided by a
# human reading the numbers, independent of any LLM — that's what makes this
# a real eval and not the LLM grading itself.
GOLDEN_CASES = [
    {
        "name": "clearly_promising_large_sample",
        "result": {
            "window": 50, "horizon": 50,
            "train": {"n": 50000, "hit_rate": 0.58, "z": 35.7, "p_value": 0.0},
            "test": {"n": 20000, "hit_rate": 0.57, "z": 19.8, "p_value": 0.0},
            "test_economics": {"avg_abs_move_dollars": 800.0, "avg_price_level": 63000.0,
                                "round_trip_cost_dollars": 5.0, "ev_per_trade_dollars": 107.0,
                                "economically_significant": True},
        },
        "expected_assessment": "promising",
        "expected_sample_size_concern": False,
    },
    {
        "name": "tiny_sample_spurious_looking_edge",
        "result": {
            "window": 10, "horizon": 50,
            "train": {"n": 40, "hit_rate": 0.65, "z": 1.9, "p_value": 0.06},
            "test": {"n": 15, "hit_rate": 0.67, "z": 1.3, "p_value": 0.19},
            "test_economics": {"avg_abs_move_dollars": 50.0, "avg_price_level": 63000.0,
                                "round_trip_cost_dollars": 126.0, "ev_per_trade_dollars": -109.0,
                                "economically_significant": False},
        },
        "expected_assessment": "unpromising",
        "expected_sample_size_concern": True,
    },
    {
        "name": "statistically_significant_but_uneconomic",
        "result": {
            "window": 20, "horizon": 50,
            "train": {"n": 132000, "hit_rate": 0.508, "z": 5.8, "p_value": 6.6e-9},
            "test": {"n": 56000, "hit_rate": 0.508, "z": 3.8, "p_value": 1.5e-4},
            "test_economics": {"avg_abs_move_dollars": 10.0, "avg_price_level": 63000.0,
                                "round_trip_cost_dollars": 126.0, "ev_per_trade_dollars": -125.8,
                                "economically_significant": False},
        },
        "expected_assessment": "unpromising",
        "expected_sample_size_concern": False,
    },
    {
        "name": "overfitting_train_test_divergence",
        "result": {
            "window": 400, "horizon": 50,
            "train": {"n": 40000, "hit_rate": 0.71, "z": 44.5, "p_value": 0.0},
            "test": {"n": 17000, "hit_rate": 0.51, "z": 1.3, "p_value": 0.19},
            "test_economics": {"avg_abs_move_dollars": 200.0, "avg_price_level": 63000.0,
                                "round_trip_cost_dollars": 126.0, "ev_per_trade_dollars": -122.0,
                                "economically_significant": False},
        },
        "expected_assessment": "unpromising",
        "expected_sample_size_concern": False,
    },
    {
        "name": "borderline_marginal_significance",
        "result": {
            "window": 300, "horizon": 50,
            "train": {"n": 30000, "hit_rate": 0.513, "z": 4.5, "p_value": 6.8e-6},
            "test": {"n": 13000, "hit_rate": 0.511, "z": 2.5, "p_value": 0.012},
            "test_economics": {"avg_abs_move_dollars": 300.0, "avg_price_level": 63000.0,
                                "round_trip_cost_dollars": 126.0, "ev_per_trade_dollars": 6.6,
                                "economically_significant": True},
        },
        "expected_assessment": "borderline",
        "expected_sample_size_concern": False,
    },
]


def score_case(case: dict, verdict, llm_result) -> dict:
    if verdict is None:
        return {"name": case["name"], "passed": False,
                "reason": f"no valid verdict (llm_mode={getattr(llm_result, 'mode', 'n/a')})"}

    assessment_ok = verdict.assessment == case["expected_assessment"]
    # sample_size_concern is graded leniently: only penalize a confident FALSE
    # when it should be TRUE (missing a real small-sample problem is worse
    # than an over-cautious flag on a large, genuinely fine sample).
    concern_ok = (not case["expected_sample_size_concern"]) or verdict.sample_size_concern

    passed = assessment_ok and concern_ok
    return {
        "name": case["name"],
        "passed": passed,
        "expected_assessment": case["expected_assessment"],
        "actual_assessment": verdict.assessment,
        "expected_sample_size_concern": case["expected_sample_size_concern"],
        "actual_sample_size_concern": verdict.sample_size_concern,
        "rationale": verdict.rationale,
        "llm_mode": llm_result.mode,
        "latency_ms": llm_result.latency_ms,
    }


def main() -> int:
    backend = LLMBackend()
    print(f"Judge eval running via: {backend.mode_label}\n")
    if not backend.is_live:
        # Not a failure -- an environment without a live LLM backend (e.g. a
        # CI runner with no Ollama server and no ANTHROPIC_API_KEY) can't
        # meaningfully run this eval (grading the stub against golden labels
        # is meaningless, the stub has no judgment to evaluate), so this
        # exits 0/SKIPPED rather than a nonzero failure code. Distinguishing
        # "infrastructure not available" from "the eval ran and something is
        # actually wrong" matters for CI: only the latter should ever be red.
        print("[SKIPPED] No live LLM backend available (no ANTHROPIC_API_KEY, no reachable "
              "Ollama) — the judge eval requires a live backend to mean anything. Run this "
              "locally with Ollama reachable (or ANTHROPIC_API_KEY set) to see real results.")
        return 0

    results = []
    for case in GOLDEN_CASES:
        verdict, llm_result = call_judge(backend, case["result"])
        scored = score_case(case, verdict, llm_result)
        results.append(scored)
        status = "PASS" if scored["passed"] else "FAIL"
        print(f"[{status}] {case['name']}: expected={case['expected_assessment']} "
              f"actual={scored.get('actual_assessment')} "
              f"(sample_size_concern expected={case['expected_sample_size_concern']} "
              f"actual={scored.get('actual_sample_size_concern')})")
        if not scored["passed"]:
            print(f"         rationale: {scored.get('rationale', scored.get('reason'))}")

    passed = sum(1 for r in results if r["passed"])
    total = len(results)
    print(f"\n{passed}/{total} golden cases passed ({100 * passed / total:.0f}%)")

    log_path = Path(__file__).parent / "eval_judge_results.jsonl"
    with open(log_path, "w") as f:
        for r in results:
            f.write(json.dumps(r) + "\n")
        f.write(json.dumps({"summary": True, "backend": backend.mode_label,
                             "passed": passed, "total": total,
                             "timestamp": time.time()}) + "\n")
    print(f"Full results: {log_path}")

    # This harness exits 0 as long as it actually ran and scored every case —
    # a low pass rate is a real, informative finding about judge quality
    # (see README), not a CI failure to block on. Blocking CI on an 8B local
    # model's reasoning quality would be the wrong signal; the code guardrail
    # (not the judge) makes the real promotion decision precisely because of
    # findings like this one. Only fail if the harness itself couldn't run.
    return 0


if __name__ == "__main__":
    sys.exit(main())
