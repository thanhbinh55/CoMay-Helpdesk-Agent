"""Multi-turn troubleshooting (module 05).

The case lives in `tried`, the list of codes that A keeps in its checkpoint. Besides finished repair
steps it holds what the customer already told us, so nothing is asked twice and a restart loses
nothing:

    symptom:double_type   scope:one   swap_cable   offered:clean_switch   skipped:swap_switch
    asked:scope           model:KB75  fixed

`offered` is a step waiting for its result. It becomes a finished or a skipped step once the customer
answers.

A turn is three calls: `note` reads the message, `query` builds the search that A sends through the
gateway, `decide` picks one step from the passages that came back. Every function is pure. Repair
steps come only from passages of the right model, quoted word for word with their source.
"""

import re
from collections.abc import Callable
from functools import lru_cache
from typing import Literal

from pydantic import ValidationError

from gomay.contracts.agent import Session, Triage
from gomay.contracts.base import Contract, Text
from gomay.contracts.knowledge import Passage
from gomay.contracts.quality import Claim, Draft

from .concepts import SYMPTOMS, find_concepts, find_scope
from .retrieval import Chunk, Policies, default_policies
from .safety import strip_instructions
from .text import normalise

SYMPTOM_LABELS = {
    "double_type": "gõ một lần ra hai ký tự",
    "dead_key": "phím không nhận",
    "no_connect": "máy tính không nhận bàn phím",
}
_SCOPED_FAULTS = {
    ("double_type", "one"): "một phím gõ ra hai ký tự",
    ("double_type", "many"): "nhiều phím gõ ra hai ký tự",
    ("dead_key", "one"): "một phím không nhận",
    ("dead_key", "many"): "nhiều phím không nhận",
}
STEP_LABELS = {
    "check_scope": "xác định lỗi ở một hay nhiều phím",
    "clean_switch": "vệ sinh switch",
    "reseat_switch": "gắn lại switch",
    "swap_switch": "đổi switch với phím khác",
    "swap_cable": "đổi cáp",
    "change_port": "đổi cổng USB",
}
ASK_SYMPTOM = (
    "Bàn phím đang bị gì: gõ một lần ra hai ký tự, có phím không nhận, "
    "hay máy tính không nhận bàn phím?"
)
# What customers call each step, folded. Order matters only for reading, every match counts.
STEP_PHRASES = {
    "swap_cable": ("doi cap", "thay cap", "cap khac", "cap moi", "doi day", "thay day", "day khac"),
    "change_port": (
        "cong khac",
        "doi cong",
        "cong usb khac",
        "cam thang",
        "khong qua hub",
        "may khac",
    ),
    "clean_switch": ("ve sinh", "thoi bui", "lau sach", "lam sach", "xit bui", "thoi sach"),
    "reseat_switch": ("gan lai", "lap lai", "cam lai switch", "kiem tra chan", "thao switch"),
    "swap_switch": ("doi switch", "thay switch", "switch khac", "trao switch", "doi cho switch"),
}
# These faults depend on how many keys fail, so staff need the answer even without a guide.
_KEY_FAULTS = frozenset({"double_type", "dead_key"})

_DONE = re.compile(r"\b(?:da|roi|xong|vua|moi (?=doi|thay|cam|gan|ve sinh))\b")
_NOT_DONE = re.compile(
    r"\b(?:de (?:minh|em|toi|tui|anh)|chua(?! het)|khong biet|se|dinh|muon|co can|co nen|phai khong|neu)\b"
)
_QUESTION = re.compile(
    r"\b(?:neu|lieu|co phai|co nen|co can|gia su|khong biet da)\b|"
    r"\b(?<!van )(?<!luc duoc luc )(?:khong|chua|hay sao|duoc khong)(?: a| vay| nhi)?$"
)
_CANNOT = re.compile(
    r"\b(?:khong co (?:cap|day|cong|switch|do)|khong biet (?:cach )?(?:thao|lam|doi|thay)|"
    r"khong (?:thao|lam|doi|thay) duoc|khong dam|chiu|khong ranh)\b"
)
_STILL = re.compile(
    r"\b(?:van (?:bi|con|loi|the|vay|nhu cu|khong|chua|go|ra|y)|van y nguyen|"
    r"(?:khong|chua|chang|dau) (?:(?:co|he) )?(?:het|an thua|do|khoi|on|nhan|duoc|hoat dong|binh thuong)|"
    r"het (?:bi |loi )?dau|"
    r"(?<!khong )con (?:loi|bi)|loi con|nhu cu|y nguyen|bi lai|"
    r"lai (?:bi|loi|hong)|tai phat)\b|^(?:van |thi )?(?:con|chua|co|van)(?: (?:a|em|anh|shop|ban|nha|nhe))*$"
)
_FIXED = re.compile(
    r"\b(?:het (?:loi|bi|roi|dup)|(?:duoc|on|ngon|binh thuong|khoi|tot|nhan) (?:roi|lai|lai roi)|"
    r"hoat dong (?:lai|binh thuong|tot)|da (?:khoi|on)|khong con (?:bi|loi)|chay ngon)\b|"
    r"^(?:da )?het(?: (?:a|em|anh|shop|ban|nha|nhe))*$"
)

Kind = Literal["ask", "guide", "resolved", "handoff"]
_STATUS = {"ask": "NEED_INPUT", "guide": "DONE", "resolved": "DONE", "handoff": "HUMAN_PENDING"}


class Handoff(Contract):
    """Field names match D's `build_handoff_packet`, so A can pass `**handoff.model_dump()`."""

    reason: Text
    summary: Text
    symptoms: list[Text]
    tried_steps: list[Text]
    missing_evidence: list[Text]


class SupportDecision(Contract):
    kind: Kind
    draft: Draft
    tried: list[Text]
    step: Text | None = None
    handoff: Handoff | None = None

    @property
    def status(self) -> str:
        """Turn status for A once the verifier passes."""
        return _STATUS[self.kind]


def describe_fault(symptom: str | None, scope: str | None) -> str:
    return _SCOPED_FAULTS.get((symptom, scope)) or SYMPTOM_LABELS.get(symptom, "lỗi chưa rõ")


def _value(tried: list[str], prefix: str) -> str | None:
    return next((t.partition(":")[2] for t in reversed(tried) if t.startswith(f"{prefix}:")), None)


def _replace(tried: list[str], prefix: str, value: str | None) -> list[str]:
    kept = [t for t in tried if not t.startswith(f"{prefix}:")]
    return [*kept, f"{prefix}:{value}"] if value else kept


def _settle(tried: list[str]) -> list[str]:
    """The pending step got its answer."""
    return [t for t in tried if t != "asked:result" and not t.startswith("offered:")]


def _closed(tried: list[str]) -> set[str]:
    """Steps that must not be offered again."""
    return {t.removeprefix("skipped:").removeprefix("offered:") for t in tried}


def _statements(message: str) -> str:
    """Keep reports before a separate question, never infer outcomes from that question."""
    reports = []
    for clause in re.split(r"[,.;!\n]+|(?<=\?)", message):
        clause = re.sub(
            r"\b(?:phải làm sao|xử lý thế nào|làm gì bây giờ)\s*\?$", "", clause, flags=re.I
        )
        text = normalise(clause)
        if "?" in clause or (text != "chua" and _QUESTION.search(text)):
            continue
        reports.append(clause)
    return ", ".join(reports)


def _steps_done(message: str) -> list[str]:
    """Steps the customer says they finished. A question or a plan does not count."""
    found = []
    for clause in re.split(r"[,.;!?\n]+|\b(?:nhưng|mà|rồi thì)\b", message):
        text = normalise(clause)
        if _DONE.search(text) and not _NOT_DONE.search(text):
            found += [
                s
                for s, names in STEP_PHRASES.items()
                if any(f" {n} " in f" {text} " for n in names)
            ]
    return found


def note(message: str, tried: list[str]) -> list[str]:
    """Update the case from one customer message. Unrelated messages change nothing."""
    message = _statements(message)
    text = normalise(message)
    symptom = next(iter(find_concepts(message, SYMPTOMS)), None)
    outcome = None
    if _CANNOT.search(text) or (text == "chua" and "asked:result" in tried):
        outcome = "cannot"
    elif _STILL.search(text):
        outcome = "still"
    elif _FIXED.search(text) or re.search(r"\bhết hẳn\b", message, re.I):
        if "khong con bi" in text:
            symptom = None
        if not symptom:
            outcome = "fixed"
    return _record(tried, symptom, find_scope(message), _steps_done(message), outcome)


def _record(
    tried: list[str], symptom: str | None, scope: str | None, done: list[str], outcome: str | None
) -> list[str]:
    """Apply one reading, keeping completed, skipped and outstanding steps disjoint."""
    previous = _value(tried, "symptom")
    offered = _value(tried, "offered")
    changed_fault = bool(previous and symptom and previous != symptom)
    changed_scope = bool(scope and scope != _value(tried, "scope"))
    tried = list(tried)
    if "fixed" in tried and (outcome == "still" or symptom):
        tried.remove("fixed")
    if symptom and symptom != previous:
        tried = _replace(tried, "symptom", symptom)
        if previous:
            tried = _replace(tried, "scope", None)
    if scope and (changed_scope or changed_fault):
        tried = _replace(tried, "scope", scope)

    if offered:
        if offered in done or (offered == "check_scope" and scope):
            tried = [*_settle(tried), offered]
        elif changed_fault or changed_scope or outcome == "cannot":
            tried = [*_settle(tried), f"skipped:{offered}"]
        elif outcome in ("fixed", "still") and offered != "check_scope" and not done:
            tried = [*_settle(tried), offered]
    if outcome == "fixed" and _value(tried, "symptom"):
        tried = [*_settle(tried), "fixed"]
    outdated = {f"{prefix}:{step}" for step in done for prefix in ("skipped", "unclear")}
    return list(dict.fromkeys(t for t in [*tried, *done] if t not in outdated))


class _Reading(Contract):
    symptom: Literal["double_type", "dead_key", "no_connect"] | None
    scope: Literal["one", "many"] | None
    done_steps: list[
        Literal["swap_cable", "change_port", "clean_switch", "reseat_switch", "swap_switch"]
    ]
    outcome: Literal["fixed", "still", "cannot"] | None


def note_with_model(
    message: str, tried: list[str], model_call: Callable[[str, dict], dict]
) -> list[str]:
    """Rules first. The model reads only what the rules could not, and may only pick known codes."""
    updated = note(message, tried)
    message = _statements(message)
    if updated != tried or not message.strip() or _NOT_DONE.search(normalise(message)):
        return updated
    payload = {
        "task": "Đọc tin nhắn của khách đang được hỗ trợ sửa bàn phím và điền các trường.",
        "rules": [
            "Chỉ ghi điều khách nói rõ. Không chắc thì dùng null hoặc danh sách rỗng.",
            "symptom: double_type là gõ một lần ra nhiều ký tự, dead_key là phím không ra chữ, "
            "no_connect là máy không nhận bàn phím.",
            "done_steps: chỉ ghi bước khách đã làm xong. Câu hỏi hoặc dự định không tính.",
            "outcome: fixed là đã hết lỗi, still là còn lỗi, cannot là không làm được bước vừa gợi ý.",
        ],
        "output": {
            "symptom": "double_type | dead_key | no_connect | null",
            "scope": "one | many | null",
            "done_steps": list(STEP_PHRASES),
            "outcome": "fixed | still | cannot | null",
        },
        "data": {"message": message, "last_step": _value(tried, "offered")},
    }
    try:
        read = _Reading.model_validate(model_call("support_note", payload))
    except (ValidationError, RuntimeError):
        return updated
    # Closing a case requires an explicit customer confirmation recognised by note().
    if read.outcome == "fixed":
        return updated
    return _record(tried, read.symptom, read.scope, read.done_steps, read.outcome)


class SupportGuide:
    """Repair steps read from the tags in `data/policies`, so the skill and the search share one list."""

    def __init__(self, policies: Policies):
        self.policies = policies
        self.steps = [c for c in policies.index if "step" in c.tags]
        for chunk in self.steps:
            if any(chunk.tags[k] not in STEP_LABELS for k in ("step", "after") if k in chunk.tags):
                raise ValueError(f"{chunk.passage.chunk_id} · Mã bước không được hỗ trợ.")
        self.models = sorted({c.passage.sku for c in self.steps if c.passage.sku})

    def _open_steps(self, sku: str | None, tried: list[str], steps: list[Chunk]) -> list[Chunk]:
        """Steps that fit this model, fault and scope and were not tried, in document order."""
        symptom, scope, closed = _value(tried, "symptom"), _value(tried, "scope"), _closed(tried)
        fitting = []
        for chunk in steps:
            tags = chunk.tags
            if chunk.passage.sku not in (None, sku) or tags["step"] in closed:
                continue
            if symptom and tags["symptom"] != symptom:
                continue
            if tags["step"] == "check_scope" and (scope or "asked:scope" in tried):
                continue
            if "scope" in tags and scope != tags["scope"]:
                continue
            # An unanswered follow-up may advance to a conditional instruction. Explicit
            # inability or a scope correction must block dependent work.
            after = tags.get("after")
            if after and not {after, f"unclear:{after}", f"offered:{after}"}.intersection(tried):
                continue
            fitting.append(chunk)
        return fitting

    def query(self, triage: Triage, tried: list[str], message: str) -> str:
        """Search text for this turn. It names the next useful step, so the right passage ranks high."""
        symptom, scope = _value(tried, "symptom"), _value(tried, "scope")
        sku = triage.sku or _value(tried, "model")
        if not symptom or _value(tried, "model") not in (None, sku):
            return message
        parts = [sku or "", describe_fault(symptom, scope)]
        if following := self._open_steps(sku, tried, self.steps):
            parts.append(following[0].passage.content)
        return " ".join(p for p in parts if p)

    def decide(
        self, session: Session, triage: Triage, tried: list[str], passages: list[Passage]
    ) -> SupportDecision:
        del session  # Part of the contract. The decision depends only on the case.
        model = _value(tried, "model")
        if model and triage.sku != model:
            if triage.sku:
                return self._hand_off(triage, tried)
            triage = triage.model_copy(update={"sku": model})
        if "fixed" in tried:
            return _say(
                "resolved",
                "Mình ghi nhận bàn phím đã hết lỗi. Nếu lỗi quay lại, bạn nhắn mình nhé.",
                tried,
            )
        symptom, asked = _value(tried, "symptom"), {t for t in tried if t.startswith("asked:")}
        bare = bool(tried) and tried == [t for t in tried if t in STEP_LABELS]
        if not symptom and not bare and "asked:symptom" not in asked:
            return _ask("symptom", ASK_SYMPTOM, tried)
        offered = _value(tried, "offered")
        if offered == "check_scope":
            tried = _settle(tried)
        elif offered:
            if "asked:result" not in asked:
                label = STEP_LABELS[offered]
                return _ask("result", f"Bạn đã {label} chưa, và lỗi còn hay hết?", tried)
            tried = [*_settle(tried), f"skipped:{offered}", f"unclear:{offered}"]

        steps = self._verified(passages)
        if symptom and (usable := self._open_steps(triage.sku, tried, steps)):
            if triage.sku:
                tried = _replace(tried, "model", triage.sku)
            return self._guide(usable[0], tried)

        if not triage.sku and "asked:sku" not in asked:
            models = " hay ".join(self.models)
            return _ask("sku", f"Bạn đang dùng mẫu bàn phím nào, {models}?", tried)
        spreads = symptom in _KEY_FAULTS or not symptom
        if spreads and not _value(tried, "scope") and "asked:scope" not in asked:
            return _ask("scope", "Lỗi xảy ra ở một phím hay nhiều phím?", tried)
        return self._hand_off(triage, tried)

    def _verified(self, passages: list[Passage]) -> list[Chunk]:
        # A gateway can return a valid ID with a different SKU, version or body.
        clean = {
            p.model_copy(update={"content": strip_instructions(p.content).text}) for p in passages
        }
        return [c for c in self.steps if c.passage in clean]

    def infer_symptom(self, sku: str | None, passages: list[Passage]) -> str | None:
        """The one fault that the passages written for this model agree on."""
        found = {
            c.tags["symptom"]
            for c in self._verified(passages)
            if c.passage.sku and c.passage.sku == sku
        }
        return found.pop() if len(found) == 1 else None

    def _guide(self, chunk: Chunk, tried: list[str]) -> SupportDecision:
        step, ref = chunk.tags["step"], chunk.passage.chunk_id
        quote = chunk.passage.content
        if step == "check_scope":
            tried = [*tried, "asked:scope"]
            follow_up = "Bạn đang gặp ở một phím hay nhiều phím?"
        else:
            follow_up = "Làm xong bước này, lỗi còn hay hết?"
        return SupportDecision(
            kind="guide",
            step=step,
            tried=_replace(tried, "offered", step),
            draft=Draft(
                message=f"{quote} [{ref}]\n{follow_up}",
                claims=[Claim(claim=quote, refs=[ref])],
                call_ids=[],
            ),
        )

    def _hand_off(self, triage: Triage, tried: list[str]) -> SupportDecision:
        symptom, scope = _value(tried, "symptom"), _value(tried, "scope")
        fault = describe_fault(symptom, scope)
        previous = _value(tried, "model")
        model = previous or triage.sku or "bàn phím chưa rõ mẫu"
        done = [STEP_LABELS[t] for t in tried if t in STEP_LABELS and t != "check_scope"]
        skipped = [STEP_LABELS[s] for t in tried if (s := t.removeprefix("skipped:")) != t]
        known = any(
            c.tags["symptom"] == symptom and c.passage.sku in (None, triage.sku) for c in self.steps
        )
        missing = []
        if not triage.sku:
            missing.append("Mẫu bàn phím")
        if not symptom:
            missing.append("Triệu chứng cụ thể")
        if symptom in _KEY_FAULTS and not scope:
            missing.append("Lỗi ở một hay nhiều phím")
        if not known:
            missing.append(f"Hướng dẫn cho {model}: {fault}")
        missing += [f"Khách chưa làm được: {s}" for s in skipped]
        reason = (
            "Đã hết bước phù hợp trong tài liệu."
            if known
            else "Chưa có hướng dẫn đúng mẫu và lỗi này."
        )
        if previous and triage.sku and previous != triage.sku:
            reason = "Mẫu bàn phím đã thay đổi, cần xác nhận lại thông tin."
            missing.append(f"Xác nhận mẫu {previous} hay {triage.sku}")
        tried_text = f"đã {', '.join(done)}" if done else "chưa thử bước nào"
        summary = f"{model}, {fault}, {tried_text}."
        return SupportDecision(
            kind="handoff",
            tried=tried,
            handoff=Handoff(
                reason=reason,
                summary=summary,
                symptoms=[fault],
                tried_steps=done,
                missing_evidence=missing,
            ),
            draft=Draft(
                message=f"{reason} Mình cần nhân viên kiểm tra tiếp.\nThông tin gửi kèm: {summary}",
                claims=[],
                call_ids=[],
            ),
        )


def _say(kind: Kind, message: str, tried: list[str]) -> SupportDecision:
    return SupportDecision(
        kind=kind, tried=tried, draft=Draft(message=message, claims=[], call_ids=[])
    )


def _ask(what: str, question: str, tried: list[str]) -> SupportDecision:
    return _say("ask", question, [*tried, f"asked:{what}"])


@lru_cache(maxsize=1)
def default_guide() -> SupportGuide:
    return SupportGuide(default_policies())


def next_support_step(
    session: Session, triage: Triage, tried: list[str], passages: list[Passage]
) -> Draft:
    """Contract v1 entry point. The caller fills `call_ids` with the search that gave `passages`."""
    guide = default_guide()
    if not _value(tried, "symptom") and (symptom := guide.infer_symptom(triage.sku, passages)):
        tried = [*tried, f"symptom:{symptom}"]
    return guide.decide(session, triage, tried, passages).draft
