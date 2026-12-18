"""A second reader for meaning (F10). It sees the draft and the evidence, never the conversation, and has
no tools. Code checks have already passed, so it only looks for what patterns cannot see."""

import json
from dataclasses import asdict

from gomay.contracts.quality import Draft, Failure, Verdict
from gomay.contracts.shop import OrderResult, SearchResult
from gomay.harness.plugin import RunState
from gomay.harness.types import Message
from gomay.models.base import ModelClient, ModelError
from gomay.models.structured import SYSTEM, complete_json

from .host import Host
from .prompts import REVIEW_RULES, REVIEW_TASK
from .tools import return_check


class Reviewer:
    def __init__(self, model: ModelClient | None = None, *, max_calls: int = 8) -> None:
        self.model = model
        self.max_calls = max_calls

    def __call__(self, run: RunState, draft: Draft) -> list[Failure]:
        if run.usage.requests >= self.max_calls:
            return []
        host: Host = run.host
        # A lost reply that was settled by reading the receipt back is history, not evidence.
        evidence = [
            r.model_dump(mode="json", exclude={"call_id"})
            for r in host.evidence
            if not isinstance(r, SearchResult)
            and not (host.receipts and not r.ok and r.error in ("WRITE_UNKNOWN", "TIMEOUT"))
        ]
        checks = [
            {"order_id": r.data.order_id, **return_check(r.data, host.session.as_of)}
            for r in host.evidence
            if isinstance(r, OrderResult)
        ]
        payload = {
            "task": REVIEW_TASK,
            "rules": REVIEW_RULES,
            "output": {
                "decision": "pass | revise",
                "failures": [{"rule": "string", "expected": "string", "seen": "string"}],
            },
            "data": {
                "question": " ".join(run.questions),
                "waiting_approval": run.context.get("waiting_approval", []),
                "draft": draft.message,
                "policies": {p.chunk_id: p.content for p in host.passages.values()},
                "tool_results": evidence,
                "return_checks": checks,
                "completed_transactions": [
                    r.model_dump(mode="json") for r in [*host.settled, *host.receipts]
                ],
            },
        }

        def record(reply, problem):
            run.session.append("plugin.review", ok=problem is None, usage=asdict(reply.usage))

        try:
            verdict = complete_json(
                self.model or run.model,
                SYSTEM,
                [Message("user", json.dumps(payload, ensure_ascii=False))],
                Verdict,
                retries=0,
                deadline=run.deadline,
                signal=run.signal,
                on_reply=record,
            )
        except ModelError as error:
            # The code checks already passed. A missing second opinion is logged, not fatal.
            run.session.append("plugin.review", ok=False, error=error.kind)
            host.trace("review_skipped", error=error.kind)
            return []
        host.trace("review", decision=verdict.decision, failure_count=len(verdict.failures))
        return verdict_failures(verdict)


def verdict_failures(verdict: Verdict) -> list[Failure]:
    if verdict.decision == "pass":
        return []
    return verdict.failures or [
        Failure(rule="verification", expected="nội dung được xác minh", seen=verdict.decision)
    ]
