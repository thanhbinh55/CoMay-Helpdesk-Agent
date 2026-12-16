import pytest

from gomay.contracts.quality import Claim, Draft, Event
from gomay.contracts.shop import SearchResult
from gomay.quality.verify import verify


@pytest.mark.parametrize(
    "days,ref,audit,allowed",
    [
        (7, "doi-tra#1", True, True),
        (30, "doi-tra#1", True, False),
        (7, "doi-tra#99", True, False),
        (7, "doi-tra#1", False, False),
    ],
)
def test_verbatim_claims(days, ref, audit, allowed, session, examples):
    result = SearchResult.model_validate(examples["tool_examples"][2]["result"])
    text = result.data[0].content.replace("7", str(days))
    draft = Draft(
        message=f"{text} [{ref}]", claims=[Claim(claim=text, refs=[ref])], call_ids=["t3"]
    )
    event = Event(
        run_id=session.run_id,
        seq=1,
        at=session.as_of,
        channel="audit",
        event="tool",
        call_id="t3",
        request_id=None,
        actor_id="gateway",
        details={"name": "search_policy", "ok": True},
    )
    verdict = verify(session, draft, [result], [event] if audit else [])
    assert (verdict.decision == "pass") == allowed
