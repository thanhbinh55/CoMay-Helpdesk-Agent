from gomay.contracts.agent import Session, Step, Triage
from gomay.contracts.knowledge import Fact

DEMO_MESSAGE = "Đơn GM1024 bị lỗi phím cách. Còn KB68 thì đổi giúp mình. Nếu hết, mình có được hoàn tiền không?"


def model_call(purpose: str, payload: dict) -> dict:
    raise NotImplementedError("A1 · Nối model chung và tính ngân sách.")


def plan(session: Session, message: str, facts: list[Fact], history: list[dict]) -> Triage:
    # TODO(A1): replace the fixed demo input with validated model output and retries.
    if message != DEMO_MESSAGE:
        raise NotImplementedError("A1 · Demo chỉ nhận câu hỏi mẫu X02.")
    return Triage(
        intent="return_request",
        order_id="GM1024",
        phone=None,
        sku="KB68",
        steps=[
            Step(when="in_stock", op="exchange"),
            Step(when="out_of_stock", op="explain_refund"),
        ],
    )
