"""Minimal, self-built span tracer (Phase 7 observability).

This is deliberately NOT a hosted platform (Langfuse/LangSmith) — this repo
can't sign up for a hosted account inside an automated build environment.
What's built instead is real, working span-based tracing (root span per run,
child span per LangGraph node execution, wall-clock start/end/duration,
node-specific attributes) written to a committed JSONL trace file — the same
shape (trace_id, span_id, parent_span_id, name, start/end, attributes) that
OpenTelemetry-based tools like Langfuse/Phoenix use, so swapping this for a
real backend later means changing where spans are SENT, not how they're
PRODUCED. See README Roadmap for that swap-in as still-open work.
"""

from __future__ import annotations

import json
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


class Tracer:
    def __init__(self, trace_path: str, trace_id: str | None = None):
        self.trace_path = Path(trace_path)
        self.trace_path.parent.mkdir(parents=True, exist_ok=True)
        self.trace_id = trace_id or str(uuid.uuid4())
        self._file = open(self.trace_path, "a")

    @contextmanager
    def span(self, name: str, parent_span_id: str | None = None, **attributes):
        span_id = str(uuid.uuid4())
        start = time.perf_counter()
        start_wall = time.time()
        record = {"trace_id": self.trace_id, "span_id": span_id,
                   "parent_span_id": parent_span_id, "name": name,
                   "start_wall": start_wall, "attributes": dict(attributes)}
        try:
            yield record
        finally:
            end = time.perf_counter()
            record["duration_ms"] = (end - start) * 1000
            record["end_wall"] = time.time()
            self._file.write(json.dumps(record, default=str) + "\n")
            self._file.flush()

    def close(self):
        self._file.close()


def summarize_trace(trace_path: str) -> dict:
    """Reads a committed trace file and produces a per-span-name latency
    breakdown — the report you'd pull up first when asking 'where did the
    time go' for one run."""
    spans = []
    with open(trace_path) as f:
        for line in f:
            spans.append(json.loads(line))

    by_name: dict[str, list[float]] = {}
    for s in spans:
        by_name.setdefault(s["name"], []).append(s["duration_ms"])

    summary = {}
    total_ms = sum(s["duration_ms"] for s in spans if s.get("parent_span_id") is None)
    for name, durations in by_name.items():
        summary[name] = {
            "count": len(durations),
            "total_ms": sum(durations),
            "mean_ms": sum(durations) / len(durations),
            "max_ms": max(durations),
        }
    return {"total_spans": len(spans), "root_total_ms": total_ms, "by_span_name": summary}
