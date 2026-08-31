"""Correctness checks for load_pipeline_output.py against a small
hand-constructed JSONL fixture — the actual failure mode being guarded
against (silently computing the wrong imbalance from the C++ pipeline's
output, e.g. a sign flip or scale error) would otherwise only surface as
puzzling downstream statistics, not a loud failure.
"""

from __future__ import annotations

import json
import math
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from load_pipeline_output import load_from_pipeline, load_pipeline_jsonl, pipeline_replay_arrays  # noqa: E402

g_checks = 0
g_failures = 0


def check(cond: bool, msg: str) -> None:
    global g_checks, g_failures
    g_checks += 1
    if not cond:
        g_failures += 1
        print(f"FAIL: {msg}")


FIXTURE_ROWS = [
    {"seq": 1, "price": 6300000, "qty": 100, "is_buy": True, "bid_qty_before": 300, "ask_qty_before": 100, "matched": True},
    {"seq": 2, "price": 6300100, "qty": 50, "is_buy": False, "bid_qty_before": 200, "ask_qty_before": 200, "matched": False},
    {"seq": 3, "price": 6299900, "qty": 25, "is_buy": True, "bid_qty_before": 0, "ask_qty_before": 0, "matched": True},
]


def write_fixture(path: Path) -> None:
    with open(path, "w") as f:
        for row in FIXTURE_ROWS:
            f.write(json.dumps(row) + "\n")


def test_load_pipeline_jsonl_round_trips_all_rows():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "trades.jsonl"
        write_fixture(path)
        df = load_pipeline_jsonl(path)
        check(len(df) == len(FIXTURE_ROWS), f"expected {len(FIXTURE_ROWS)} rows, got {len(df)}")
        check(list(df["seq"]) == [1, 2, 3], "seq column should preserve row order")


def test_load_pipeline_jsonl_rejects_missing_columns():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "trades.jsonl"
        with open(path, "w") as f:
            f.write(json.dumps({"seq": 1, "price": 100}) + "\n")
        try:
            load_pipeline_jsonl(path)
            check(False, "should have raised ValueError on missing columns")
        except ValueError:
            check(True, "raised ValueError as expected")


def test_load_pipeline_jsonl_rejects_empty_file():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "empty.jsonl"
        path.touch()
        try:
            load_pipeline_jsonl(path)
            check(False, "should have raised ValueError on empty file")
        except ValueError:
            check(True, "raised ValueError as expected")


def test_imbalance_sign_and_magnitude():
    import pandas as pd
    df = pd.DataFrame(FIXTURE_ROWS)
    arrays = pipeline_replay_arrays(df)

    # Row 0: bid=300, ask=100 -> imbalance = (300-100)/400 = 0.5 (bid-heavy, positive)
    check(math.isclose(arrays["imbalance"][0], 0.5, rel_tol=1e-9),
          f"expected imbalance 0.5 for bid-heavy book, got {arrays['imbalance'][0]}")
    # Row 1: bid=200, ask=200 -> imbalance = 0 (balanced)
    check(math.isclose(arrays["imbalance"][1], 0.0, abs_tol=1e-9),
          f"expected imbalance 0.0 for balanced book, got {arrays['imbalance'][1]}")
    # Row 2: bid=0, ask=0 -> undefined, must be NaN, not a divide-by-zero crash or a silent 0
    check(math.isnan(arrays["imbalance"][2]),
          f"expected NaN imbalance for empty book, got {arrays['imbalance'][2]}")


def test_price_converted_to_dollars():
    import pandas as pd
    df = pd.DataFrame(FIXTURE_ROWS)
    arrays = pipeline_replay_arrays(df)
    # 6300000 ticks / 100.0 scale (matches bench/csv_replay.hpp) = $63000.00
    check(math.isclose(arrays["price"][0], 63000.0, rel_tol=1e-9),
          f"expected price $63000.00, got {arrays['price'][0]}")


def test_matched_count():
    import pandas as pd
    df = pd.DataFrame(FIXTURE_ROWS)
    arrays = pipeline_replay_arrays(df)
    check(arrays["matched"] == 2, f"expected 2 matched trades, got {arrays['matched']}")
    check(arrays["n"] == 3, f"expected n=3, got {arrays['n']}")


def test_load_from_pipeline_end_to_end():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "trades.jsonl"
        write_fixture(path)
        result = load_from_pipeline(path)
        check(result["n"] == 3, "end-to-end load should produce n=3")
        check(result["matched"] == 2, "end-to-end load should produce matched=2")


if __name__ == "__main__":
    test_load_pipeline_jsonl_round_trips_all_rows()
    test_load_pipeline_jsonl_rejects_missing_columns()
    test_load_pipeline_jsonl_rejects_empty_file()
    test_imbalance_sign_and_magnitude()
    test_price_converted_to_dollars()
    test_matched_count()
    test_load_from_pipeline_end_to_end()

    print(f"{g_checks - g_failures}/{g_checks} checks passed")
    if g_failures:
        print("SOME TESTS FAILED")
        sys.exit(1)
    print("ALL TESTS PASSED")
