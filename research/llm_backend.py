"""LLM backend selection: Anthropic (if ANTHROPIC_API_KEY is set) -> local
Ollama (if reachable) -> deterministic stub, in that priority order.

Centralized here so every agent/eval component in this repo picks the same
backend the same way, and so `llm_mode` tags are consistent across every
committed log. Nothing here silently pretends a call succeeded: a failed
live call falls back to the stub for that single call and says so.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.1:8b")
ANTHROPIC_MODEL = "claude-haiku-4-5-20251001"


@dataclass
class LLMResult:
    text: str
    mode: str          # "live_anthropic" | "live_ollama:<model>" | "stub"
    latency_ms: float
    prompt_chars: int
    response_chars: int


def _ollama_reachable() -> bool:
    try:
        req = urllib.request.Request(f"{OLLAMA_HOST}/api/tags")
        with urllib.request.urlopen(req, timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def _ollama_complete(prompt: str, max_tokens: int) -> str:
    body = json.dumps({
        "model": OLLAMA_MODEL,
        "prompt": prompt,
        "stream": False,
        "options": {"num_predict": max_tokens, "temperature": 0.2},
    }).encode()
    req = urllib.request.Request(
        f"{OLLAMA_HOST}/api/generate", data=body,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read())
    return data["response"].strip()


class LLMBackend:
    """Resolved once per process (or once per test) and reused across calls."""

    def __init__(self):
        self.anthropic_client = None
        self.mode_label = "stub"

        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if api_key:
            try:
                import anthropic
                self.anthropic_client = anthropic.Anthropic(api_key=api_key)
                self.mode_label = f"live_anthropic:{ANTHROPIC_MODEL}"
                return
            except Exception:
                pass

        if _ollama_reachable():
            self.mode_label = f"live_ollama:{OLLAMA_MODEL}"
            return

        self.mode_label = "stub"

    @property
    def is_live(self) -> bool:
        return self.mode_label != "stub"

    def complete(self, prompt: str, max_tokens: int = 200) -> LLMResult:
        """Never raises. On any failure, falls back to a bare stub result for
        THIS call only (the backend's overall mode_label doesn't flip — a
        transient failure doesn't relabel every subsequent record as live)."""
        t0 = time.perf_counter()
        try:
            if self.anthropic_client is not None:
                msg = self.anthropic_client.messages.create(
                    model=ANTHROPIC_MODEL, max_tokens=max_tokens,
                    messages=[{"role": "user", "content": prompt}],
                )
                text = msg.content[0].text.strip()
                latency_ms = (time.perf_counter() - t0) * 1000
                return LLMResult(text, self.mode_label, latency_ms, len(prompt), len(text))

            if self.mode_label.startswith("live_ollama"):
                text = _ollama_complete(prompt, max_tokens)
                latency_ms = (time.perf_counter() - t0) * 1000
                return LLMResult(text, self.mode_label, latency_ms, len(prompt), len(text))
        except (urllib.error.URLError, Exception) as exc:  # noqa: BLE001 - deliberate broad catch
            latency_ms = (time.perf_counter() - t0) * 1000
            return LLMResult(f"[call_failed:{exc}]", "stub_call_failed", latency_ms, len(prompt), 0)

        latency_ms = (time.perf_counter() - t0) * 1000
        return LLMResult("", "stub", latency_ms, len(prompt), 0)
