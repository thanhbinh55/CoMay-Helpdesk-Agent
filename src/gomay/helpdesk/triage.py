"""Understand the message before the loop starts: intent, ids and conditional steps (F1, module 02)."""

import re
from collections.abc import Sequence
from dataclasses import asdict

from gomay.contracts.agent import Step, Triage
from gomay.harness.plugin import Plugin, RunState, Stop, StopReason
from gomay.harness.privacy import PHONE
from gomay.harness.session import SUMMARY_PREAMBLE, Session
from gomay.harness.types import Message
from gomay.knowledge.concepts import SYMPTOMS, find_concepts
from gomay.knowledge.text import find_skus, normalise
from gomay.models.base import ModelClient
from gomay.models.structured import InvalidOutput, complete_json

from .host import Host
from .prompts import TRIAGE

ORDER_ID = re.compile(r"(?<![A-Za-z0-9])GM\s?-?\s?([0-9]{4})(?![0-9])", re.I)
HISTORY = 6


def find_order_ids(text: str) -> list[str]:
    return list(dict.fromkeys(f"GM{digits}" for digits in ORDER_ID.findall(text)))


def take_phone(text: str) -> tuple[str, str | None]:
    """Pull the phone out of the message. Ten digits with the leading zero, or nothing."""
    found = PHONE.search(text)
    if not found:
        return text, None
    digits = re.sub(r"\D", "", found.group())
    phone = f"0{digits[-9:]}"
    return PHONE.sub("[số điện thoại]", text), phone


def _dialog(history: Sequence[Message]) -> list[Message]:
    return [
        m
        for m in history
        if m.content
        and (m.from_customer or m.role == "assistant" or m.content.startswith(SUMMARY_PREAMBLE))
    ][-HISTORY:]


def ground(triage: Triage, said: str) -> Triage:
    """Drop ids the customer never wrote. A schema checks shape, not truth."""
    updates: dict = {"phone": None}
    if triage.order_id and triage.order_id not in find_order_ids(said):
        updates["order_id"] = None
    if triage.sku and triage.sku not in find_skus(said):
        updates["sku"] = None
    return triage.model_copy(update=updates)


def by_rules(text: str, said: str) -> Triage:
    """When the model cannot classify, keep only what is certain and never invent a write."""
    orders, skus = find_order_ids(said), find_skus(said)
    if find_concepts(text, SYMPTOMS):
        intent, op = "support", "troubleshoot"
    elif find_order_ids(text):
        intent, op = "order_status", "read_order"
    else:
        intent, op = "other", "clarify"
    return Triage(
        intent=intent,
        order_id=orders[-1] if orders else None,
        phone=None,
        sku=skus[-1] if skus else None,
        steps=[Step(when="always", op=op)],
    )


def classify(model: ModelClient, text: str, run: RunState) -> tuple[Triage, int]:
    """The triage and the number of attempts. Raises InvalidOutput after three bad answers."""
    dialog = _dialog(run.session.messages)
    lines = [f"{'Khách' if m.role == 'user' else 'Shop'}: {m.content}" for m in dialog]
    before = "\n".join(["Hội thoại trước đó:", *lines, ""]) if lines else ""
    said = "\n".join([*(m.content for m in dialog if m.role == "user"), text])
    attempts = 0

    def record(reply, problem: str | None) -> None:
        nonlocal attempts
        attempts += 1
        run.session.append(
            "plugin.triage_attempt", ok=problem is None, problem=problem, usage=asdict(reply.usage)
        )

    triage = complete_json(
        model,
        TRIAGE,
        [Message("user", f"{before}Tin nhắn mới nhất:\n{text}")],
        Triage,
        deadline=run.deadline,
        signal=run.signal,
        on_reply=record,
    )
    return ground(triage, said), attempts


def last_triage(session: Session) -> Triage | None:
    events = session.of_type("plugin.triage")
    return Triage.model_validate(events[-1].data["triage"]) if events else None


class TriagePlugin(Plugin):
    """Classify each message and hand the result to the model as context."""

    def on_message(self, run: RunState, text: str) -> Stop | None:
        host: Host = run.host
        previous = last_triage(run.session)
        try:
            triage, attempts = classify(run.model, text, run)
        except InvalidOutput as error:
            host.trace("triage_failed", attempts=3)
            host.triage = by_rules(text, text)
            return Stop(StopReason.STUCK, "triage_invalid", str(error))
        # Keep the last verified subject across intent changes. Never infer a write target.
        if (
            previous
            and not find_order_ids(text)
            and not find_skus(text)
            and (
                triage.intent in {"policy", "support", "stock", "order_status"}
                or triage.intent == previous.intent == "other"
            )
        ):
            # "Còn đơn đó thì sao" keeps the subject of the conversation.
            triage = triage.model_copy(
                update={
                    "order_id": triage.order_id or previous.order_id,
                    "sku": triage.sku or previous.sku,
                }
            )
        # Validate the complete local result, but only persist the redacted model view.
        host.triage = Triage.model_validate({**triage.model_dump(), "phone": host.phone})
        run.session.append(
            "plugin.triage",
            triage=triage.model_dump(mode="json"),
            attempts=attempts,
            phone_given=host.phone is not None,
        )
        host.trace(
            "triage",
            intent=triage.intent,
            attempts=attempts,
            order_id=triage.order_id,
            phone_given=host.triage.phone is not None,
        )
        facts = triage.model_dump(mode="json", exclude={"phone"}, exclude_none=True)
        run.context.update(today=host.today.isoformat(), **facts)
        return None


def wants_cancel(text: str) -> bool:
    """ "Thôi, chỉ xem chính sách" withdraws a waiting request. A new question alone does not."""
    folded = normalise(text)
    if "?" in text or re.search(
        r"\b(dung huy|khong (?:muon |can )?huy|co the huy|neu huy|hoi (?:ve )?huy)\b", folded
    ):
        return False
    return bool(
        re.search(
            r"^thoi\b(?! gian| han)|^huy (?:r[0-9]+|de nghi|viec doi|viec hoan)\b|\b(?:khong (?:doi|hoan|can|muon (?:doi|hoan)) nua|huy (?:yeu cau|phieu|di|giup)|"
            r"doi y|rut (?:lai )?yeu cau|de sau)\b",
            folded,
        )
    )
