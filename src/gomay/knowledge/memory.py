from gomay.contracts.agent import Session
from gomay.contracts.knowledge import Fact


def recall(session: Session, query: str) -> list[Fact]:
    # TODO(B1): persist by customer, never by thread alone.
    return []


def remember(session: Session, fact: Fact) -> Fact:
    raise NotImplementedError("B1 · Kiểm quyền lưu và nguồn trước khi ghi fact.")
