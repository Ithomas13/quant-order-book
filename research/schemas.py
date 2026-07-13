"""Schema-validated structured outputs for the agent (Phase 6).

Before this file, the propose step parsed the LLM's free-text reply by
stripping non-digit characters and hoping for the best — a classic
unreliable-tool-calling failure mode. This module defines the actual
contract the LLM is asked to fill and validates every response against it
with pydantic before the agent acts on it. A response that doesn't validate
is a rejected proposal, not a silently-coerced guess.
"""

from __future__ import annotations

import json
import re

from pydantic import BaseModel, Field, ValidationError


class SignalProposal(BaseModel):
    """What the LLM must produce in the propose step."""

    window: int = Field(ge=3, le=800, description="EMA smoothing span to backtest next")
    reasoning: str = Field(min_length=1, max_length=500,
                            description="One-sentence justification grounded in prior results")


def parse_signal_proposal(raw_text: str) -> SignalProposal | None:
    """Extracts and validates a SignalProposal from an LLM response.

    Tolerates the LLM wrapping JSON in prose or code fences (small local
    models do this often) by extracting the first {...} block, but performs
    no semantic guessing beyond that — if it doesn't parse and validate, this
    returns None and the caller must fall back to a non-LLM choice, never a
    hand-rolled partial parse.
    """
    match = re.search(r"\{.*\}", raw_text, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    try:
        return SignalProposal.model_validate(data)
    except ValidationError:
        return None


class JudgeVerdict(BaseModel):
    """What the LLM must produce in the judge step."""

    assessment: str = Field(pattern="^(promising|borderline|unpromising)$")
    rationale: str = Field(min_length=20, max_length=800)
    sample_size_concern: bool = Field(
        description="True if the model believes the sample size is too small to trust")


def parse_judge_verdict(raw_text: str) -> JudgeVerdict | None:
    match = re.search(r"\{.*\}", raw_text, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    try:
        return JudgeVerdict.model_validate(data)
    except ValidationError:
        return None
