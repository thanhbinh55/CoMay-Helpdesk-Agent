"""Standalone contract v1 adapter over the helpdesk model and triage schema."""

from collections.abc import Callable

from gomay.contracts.agent import Session, Triage
from gomay.contracts.knowledge import Fact
from gomay.harness.privacy import redact
from gomay.helpdesk.offline import classify_sample
from gomay.helpdesk.policy import requested_writes
from gomay.helpdesk.prompts import TRIAGE
from gomay.helpdesk.triage import ground, take_phone
from gomay.models.config import model_from_env
from gomay.models.structured import ModelCall

DEMO_MESSAGE = "Đơn GM1024 bị lỗi phím cách. Còn KB68 thì đổi giúp mình. Nếu hết, mình có được hoàn tiền không?"


class InvalidPlan(ValueError):
    """The model exhausted its structured-output retries."""


def model_call(purpose: str, payload: dict) -> dict:
    return ModelCall(model_from_env())(purpose, payload)


def fact_context(session: Session, facts: list[Fact]) -> list[dict]:
    return [
        {"key": f.key, "value": redact(f.value)[:200], "date": f.date.isoformat()}
        for f in facts
        if f.active
        and f.customer_id == session.customer_id
        and f.date <= session.as_of.date()
        and f.key in {"switch_pref", "layout_pref", "keyboard_model", "connection_pref"}
    ]


def requested_action(message: str) -> str | None:
    """Expose a single unambiguous request to v1 clients. Approval is still required."""
    writes = requested_writes(message)
    return next(iter(writes)) if len(writes) == 1 else None


def plan(
    session: Session,
    message: str,
    facts: list[Fact],
    history: list[dict],
    *,
    model: Callable[[str, dict], dict] | None = None,
) -> Triage:
    text, phone = take_phone(message)
    text = redact(text)
    dialog = [
        {"role": m["role"], "content": redact(m["content"])}
        for m in history[-8:]
        if m["role"] in ("user", "assistant")
    ]
    if model is None:
        task = classify_sample(text)
    else:
        payload = {
            "task": TRIAGE,
            "output": Triage.model_json_schema(),
            "message": text,
            "history": dialog,
            "facts": fact_context(session, facts),
        }
        for _ in range(3):
            try:
                task = Triage.model_validate(model("triage", payload))
                break
            except (ValueError, RuntimeError) as error:
                if isinstance(error, RuntimeError) and not str(error).endswith(": bad_output"):
                    raise
                payload["correction"] = "Trả đúng một JSON, đủ các trường theo schema."
        else:
            raise InvalidPlan("Model trả sai cấu trúc 3 lần.")
    said = [m["content"] for m in dialog if m["role"] == "user"]
    return ground(task, "\n".join([*said, text])).model_copy(update={"phone": phone})
