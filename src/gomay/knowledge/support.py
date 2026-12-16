from gomay.contracts.agent import Session, Triage
from gomay.contracts.knowledge import Passage
from gomay.contracts.quality import Draft


def next_support_step(
    session: Session, triage: Triage, tried: list[str], passages: list[Passage]
) -> Draft:
    raise NotImplementedError("B3 · Chọn bước mới theo skills/support/SKILL.md.")
