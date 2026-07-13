"""Correctness smoke test for the pybind11 bindings.

Mirrors a subset of tests/test_order_book.cpp's cases, but driven entirely
through the Python binding — this proves the binding layer itself is
correct (argument marshaling, Fill conversion, enum mapping), not just that
the underlying C++ engine is correct (that's already covered separately by
the C++ test suite). Run via scripts/ci.sh, or directly:

    research/.venv/bin/python python/test_bindings.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import lob_py  # noqa: E402


def check(cond: bool, msg: str, failures: list) -> None:
    if not cond:
        failures.append(msg)
        print(f"FAIL: {msg}")


def main() -> int:
    failures: list = []

    # Simple cross: resting sell at 100 matched by an incoming buy at 100.
    book = lob_py.OrderBook(1000)
    fills = book.submit_limit(1, lob_py.Side.Sell, 100, 10, 1)
    check(len(fills) == 0, "resting sell should not generate fills on entry", failures)
    fills = book.submit_limit(2, lob_py.Side.Buy, 100, 10, 2)
    check(len(fills) == 1, "one fill expected on exact cross", failures)
    if fills:
        check(fills[0].price == 100, "fill price should be the resting order's price", failures)
        check(fills[0].qty == 10, "fill qty should be the full matched size", failures)
        check(fills[0].resting_id == 1, "resting id should be the sell order", failures)
        check(fills[0].incoming_id == 2, "incoming id should be the buy order", failures)
    check(not book.has_bid() and not book.has_ask(), "book should be empty after full cross", failures)

    # Price-time priority across two resting orders at the same price.
    book2 = lob_py.OrderBook(1000)
    book2.submit_limit(1, lob_py.Side.Sell, 100, 5, 1)
    book2.submit_limit(2, lob_py.Side.Sell, 100, 5, 2)
    fills2 = book2.submit_limit(3, lob_py.Side.Buy, 100, 5, 3)
    check(len(fills2) == 1, "should match exactly one resting order", failures)
    if fills2:
        check(fills2[0].resting_id == 1,
              "earlier-arrived order at the same price must fill first", failures)

    # Cancel removes a resting order from matching eligibility.
    book3 = lob_py.OrderBook(1000)
    book3.submit_limit(1, lob_py.Side.Sell, 100, 5, 1)
    cancelled = book3.cancel(1)
    check(cancelled, "cancel should succeed for a resting order", failures)
    fills3 = book3.submit_limit(2, lob_py.Side.Buy, 100, 5, 2)
    check(len(fills3) == 0, "cancelled order must never fill", failures)

    # Pool allocator overflow fallback: request far fewer slots than orders submitted.
    book4 = lob_py.OrderBook(2)
    for i in range(50):
        book4.submit_limit(i, lob_py.Side.Sell, 100 + i, 1, i)
    check(book4.order_count() == 50,
          "book should still be correct even when the pool arena overflows to heap fallback",
          failures)

    if failures:
        print(f"\n{len(failures)} FAILURES")
        return 1
    print("ALL PYTHON BINDING TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
