"""Dashboard API smoke test: hits every endpoint in-process (FastAPI
TestClient, no real network binding needed) and checks the response shape.
Includes the live-benchmark endpoint, so this genuinely exercises the C++
subprocess call path too, not just the static-data endpoints.

Run: research/.venv/bin/python web/test_server.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from fastapi.testclient import TestClient

from server import app

client = TestClient(app)
failures = []


def check(cond: bool, msg: str) -> None:
    if not cond:
        failures.append(msg)
        print(f"FAIL: {msg}")


def main() -> int:
    r = client.get("/api/summary")
    check(r.status_code == 200, f"/api/summary status {r.status_code}")
    body = r.json()
    check("correctness" in body and "agent_research_run" in body, "/api/summary missing keys")

    r = client.get("/api/research-log")
    check(r.status_code == 200, f"/api/research-log status {r.status_code}")
    check("records" in r.json(), "/api/research-log missing 'records'")

    r = client.get("/api/trace")
    check(r.status_code == 200, f"/api/trace status {r.status_code}")
    check("by_span_name" in r.json(), "/api/trace missing 'by_span_name'")

    r = client.get("/api/eval")
    check(r.status_code == 200, f"/api/eval status {r.status_code}")
    check("cases" in r.json(), "/api/eval missing 'cases'")

    r = client.get("/")
    check(r.status_code == 200 and "quant-order-book" in r.text, "/ index page")

    r = client.get("/static/app.js")
    check(r.status_code == 200, f"/static/app.js status {r.status_code}")

    # Live benchmark: genuinely spawns the compiled binary. Small n to stay fast.
    r = client.post("/api/run-benchmark?n=2000")
    check(r.status_code == 200, f"/api/run-benchmark status {r.status_code}: {r.text[:200]}")
    if r.status_code == 200:
        sections = r.json().get("sections", {})
        check(len(sections) == 2, f"/api/run-benchmark expected 2 sections, got {len(sections)}")

    if failures:
        print(f"\n{len(failures)} FAILURES")
        return 1
    print("ALL DASHBOARD API TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
