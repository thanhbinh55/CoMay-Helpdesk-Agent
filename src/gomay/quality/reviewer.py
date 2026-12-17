"""Read-only semantic reviewer helper (F10)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from pydantic import ValidationError

from gomay.contracts.agent import Session
from gomay.contracts.quality import Draft, Failure, Verdict
from gomay.contracts.shop import SearchResult, ToolError, ToolResult

from .sanitize import sanitize_value

ReviewerFn = Callable[[dict[str, Any]], dict[str, Any]]


def build_review_payload(
    session: Session, draft: Draft, evidence: list[ToolResult]
) -> dict[str, Any]:
    """Build a read-only sanitized payload for semantic draft review."""
    passages = [
        passage.model_dump(mode="json")
        for result in evidence
        if isinstance(result, SearchResult)
        for passage in result.data
    ]
    tool_summaries: list[dict[str, Any]] = []
    for result in evidence:
        if isinstance(result, SearchResult):
            continue
        if isinstance(result, ToolError):
            tool_summaries.append(
                {
                    "call_id": result.call_id,
                    "name": result.name,
                    "ok": False,
                    "error": result.error,
                    "hint": result.hint,
                }
            )
        else:
            tool_summaries.append(sanitize_value(result.model_dump(mode="json")))
    return {
        "run_id": session.run_id,
        "thread_id": session.thread_id,
        "as_of": session.as_of.isoformat(),
        "draft": sanitize_value(draft.model_dump(mode="json")),
        "passages": sanitize_value(passages),
        "tool_summaries": tool_summaries,
    }


def run_reviewer(
    reviewer: ReviewerFn,
    session: Session,
    draft: Draft,
    evidence: list[ToolResult],
) -> list[Failure]:
    """Run read-only semantic reviewer and validate returned Failure items."""
    payload = build_review_payload(session, draft, evidence)
    try:
        raw = reviewer(payload)
    except Exception as exc:
        return [
            Failure(
                rule="reviewer_error",
                expected="valid Verdict payload",
                seen=str(exc) or type(exc).__name__,
            )
        ]

    if not isinstance(raw, Mapping):
        return [
            Failure(
                rule="reviewer_error",
                expected="valid Verdict payload",
                seen=type(raw).__name__,
            )
        ]

    try:
        if "decision" in raw and "failures" in raw:
            verdict = Verdict.model_validate(raw)
            if verdict.decision != "pass" and not verdict.failures:
                return [
                    Failure(
                        rule="reviewer_error",
                        expected="non-empty failures for non-pass verdict",
                        seen=verdict.decision,
                    )
                ]
            return list(verdict.failures)
        if "failures" in raw and isinstance(raw["failures"], list):
            return [Failure.model_validate(item) for item in raw["failures"]]
    except (ValidationError, Exception) as exc:
        return [
            Failure(
                rule="reviewer_error",
                expected="valid Verdict payload",
                seen=str(exc) or type(exc).__name__,
            )
        ]

    return [
        Failure(
            rule="reviewer_error",
            expected="valid Verdict payload",
            seen="missing failures key",
        )
    ]
