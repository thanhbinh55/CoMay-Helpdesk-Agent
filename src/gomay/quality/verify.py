from gomay.contracts.agent import Session
from gomay.contracts.quality import Draft, Event, Failure, Verdict
from gomay.contracts.shop import SearchResult, ToolResult


def verify(
    session: Session, draft: Draft, evidence: list[ToolResult], events: list[Event]
) -> Verdict:
    """Demo supports verbatim policy quotes only."""
    # TODO(D2): verify all claims, order/amount, and approval chronology.
    audited = {e.call_id for e in events if e.run_id == session.run_id and e.channel == "audit"}
    sources = {
        p.chunk_id: p.content
        for r in evidence
        if isinstance(r, SearchResult) and r.call_id in draft.call_ids
        for p in r.data
    }
    failures = []
    for call_id in draft.call_ids:
        if call_id not in audited or not any(r.call_id == call_id for r in evidence):
            failures.append(Failure(rule="audit", expected="tool evidence", seen=call_id))
    for claim in draft.claims:
        for ref in claim.refs:
            if (
                sources.get(ref) != claim.claim
                or f"[{ref}]" not in draft.message
                or claim.claim not in draft.message
            ):
                failures.append(Failure(rule="citation", expected="verbatim quote", seen=ref))
    return Verdict(decision="handoff" if failures else "pass", failures=failures)
