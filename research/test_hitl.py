"""Verifies the LangGraph human-in-the-loop interrupt/resume mechanics.

The real 15-window run against real BTCUSDT data rejects every candidate on
economic grounds (see README) — which is the correct, honest research
outcome, but it also means the approval_node interrupt never naturally
fires in that run. This test forces a synthetic scenario where every
automated gate DOES pass, to prove the interrupt/resume plumbing itself
actually works end-to-end: pause, inspect the payload, resume with a
decision, and confirm that decision (not the LLM, not the code guardrails
alone) is what determines final promotion.

Run: research/.venv/bin/python research/test_hitl.py
"""

import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))

from langgraph.types import Command

import signal_agent as sa


def make_fake_runtime():
    """A minimal runtime whose backend is never live, so propose/judge run in
    deterministic stub mode — this test is about the interrupt mechanics, not
    about exercising a live LLM again (that's covered elsewhere)."""
    class DummyBackend:
        mode_label = "stub"
        is_live = False

    return sa.RuntimeContext(imbalance=None, price=None, backend=DummyBackend())


def run_case(auto_approve_decision: bool) -> dict:
    runtime = make_fake_runtime()
    app = sa.build_graph(runtime)

    # Monkeypatch backtest_node's dependency to force a result that clears
    # every automated gate, without needing real market data for this test.
    original = sa.backtest_engine_signal

    def fake_backtest(imbalance, price, window, horizon):
        # IID synthetic hit/PnL series (deterministic seed) so the new
        # autocorrelation-robust and deflated-Sharpe gates (added alongside
        # the SPSC ring buffer / live feed work) also clear cleanly here --
        # this test forces EVERY automated gate to pass, not just the
        # pre-existing ones, so the interrupt is still guaranteed to fire.
        rng = np.random.default_rng(42)
        test_hits = (rng.random(5000) < 0.6).astype(float)
        test_pnl = rng.normal(loc=95.0, scale=40.0, size=5000)
        return {
            "window": window,
            "horizon": horizon,
            "train": {"n": 10000, "hit_rate": 0.6, "z": 20.0, "p_value": 0.0},
            "test": {"n": 5000, "hit_rate": 0.6, "z": 14.0, "p_value": 1e-40},
            "test_economics": {
                "avg_abs_move_dollars": 500.0,
                "avg_price_level": 63000.0,
                "round_trip_cost_dollars": 5.0,
                "ev_per_trade_dollars": 95.0,  # comfortably positive -> clears the cost floor
                "economically_significant": True,
            },
            "test_hits": test_hits,
            "test_pnl": test_pnl,
        }

    sa.backtest_engine_signal = fake_backtest
    try:
        initial_state: sa.ResearchState = {
            "iteration": 0, "max_iterations": 1, "tried": [], "history": [],
            "candidate_window": 0, "proposal_reasoning": "", "backtest_result": {},
            "gate_result": {}, "judge_rationale": "", "llm_judge_mode": "stub",
            "log_path": "research/test_hitl_log.jsonl", "llm_calls": [],
        }
        thread_config = {"configurable": {"thread_id": f"hitl-test-{time.time()}"}}

        result = app.invoke(initial_state, config=thread_config)
        pending = result.get("__interrupt__")
        assert pending, "expected the graph to pause with an interrupt for an eligible candidate"
        payload = pending[0].value
        assert payload["action"] == "approve_signal_promotion"
        assert "window" in payload and "test" in payload and "test_economics" in payload

        final = app.invoke(Command(resume={"approved": auto_approve_decision, "reviewer": "test"}),
                            config=thread_config)
        assert "__interrupt__" not in final, "graph should have completed after resume"
        return final["history"][-1]
    finally:
        sa.backtest_engine_signal = original


def main() -> int:
    approved_record = run_case(auto_approve_decision=True)
    assert approved_record["auto_eligible"] is True
    assert approved_record["promoted"] is True, "approved decision should result in promoted=True"
    print(f"PASS: approved -> promoted={approved_record['promoted']}")

    rejected_record = run_case(auto_approve_decision=False)
    assert rejected_record["auto_eligible"] is True
    assert rejected_record["promoted"] is False, \
        "a candidate that cleared every code gate but was REJECTED by the human must not be promoted"
    print(f"PASS: rejected -> promoted={rejected_record['promoted']}")

    print("\nALL HITL INTERRUPT/RESUME TESTS PASSED")
    print("(This confirms: a candidate can clear every automated guardrail and STILL be blocked "
          "by a human reviewer — the interrupt/resume mechanics genuinely gate on the human's "
          "decision, not just echo the code guardrail's verdict.)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
