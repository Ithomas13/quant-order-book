"""Dashboard backend: serves the project's real, committed evidence files as
JSON, plus one live endpoint that actually executes the compiled C++
benchmark binary and returns fresh, real numbers — not a canned demo.

Run: research/.venv/bin/python web/server.py
Then open http://localhost:8000
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "research"))

app = FastAPI(title="quant-order-book dashboard")


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    records = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


@app.get("/api/summary")
def get_summary():
    path = REPO_ROOT / "bench" / "results" / "summary.json"
    if not path.exists():
        raise HTTPException(404, "summary.json not found — run scripts/run_benchmarks.sh first")
    return json.loads(path.read_text())


@app.get("/api/research-log")
def get_research_log():
    records = read_jsonl(REPO_ROOT / "research" / "research_log.jsonl")
    return {"count": len(records), "records": records}


@app.get("/api/trace")
def get_trace():
    trace_path = REPO_ROOT / "research" / "trace_log.jsonl"
    records = read_jsonl(trace_path)
    if not records:
        return {"total_spans": 0, "root_total_ms": 0, "by_span_name": {}}
    from tracing import summarize_trace  # local import: only needed here
    return summarize_trace(str(trace_path))


@app.get("/api/eval")
def get_eval():
    records = read_jsonl(REPO_ROOT / "research" / "eval_judge_results.jsonl")
    summary = next((r for r in records if r.get("summary")), None)
    cases = [r for r in records if not r.get("summary")]
    return {"summary": summary, "cases": cases}


_BENCH_LINE_RE = re.compile(r"^([a-zA-Z0-9. ]+?):\s+(.+)$")


def parse_bench_output(text: str) -> dict:
    """Parses bench_engine's plain-text stdout into structured JSON. Same
    format the CLI has always printed — this doesn't change the binary,
    just reads its real output."""
    sections: dict[str, dict] = {}
    current = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("----"):
            current = line.strip("- ").strip()
            sections[current] = {}
            continue
        m = _BENCH_LINE_RE.match(line)
        if m and current:
            key, value = m.group(1).strip(), m.group(2).strip()
            sections[current][key] = value
    return sections


@app.post("/api/run-benchmark")
def run_benchmark(n: int = 200_000, seed: int = 42, cancel_ratio: float = 0.3):
    """Actually executes the compiled C++ benchmark binary right now and
    returns real, freshly-measured numbers. Bounded n so a dashboard click
    can't launch an unbounded, slow subprocess."""
    n = max(1000, min(n, 2_000_000))
    binary = REPO_ROOT / "build" / "bench_engine"
    if not binary.exists():
        raise HTTPException(409, "build/bench_engine not built — run `make all` first")

    try:
        result = subprocess.run(
            [str(binary), "synth", str(n), str(seed), str(cancel_ratio)],
            capture_output=True, text=True, timeout=30, cwd=str(REPO_ROOT),
        )
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "benchmark run timed out")

    if result.returncode != 0:
        raise HTTPException(500, f"bench_engine exited {result.returncode}: {result.stderr}")

    return {"n": n, "seed": seed, "cancel_ratio": cancel_ratio,
            "sections": parse_bench_output(result.stdout), "raw_stdout": result.stdout}


static_dir = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


@app.get("/")
def index():
    return FileResponse(str(static_dir / "index.html"))


if __name__ == "__main__":
    import os
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run(app, host="127.0.0.1", port=port)
