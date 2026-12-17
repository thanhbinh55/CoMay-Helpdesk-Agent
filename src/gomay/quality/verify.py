"""Deterministic verifier and optional semantic reviewer gate (Module 09)."""

from __future__ import annotations

import re

from gomay.contracts.agent import Session
from gomay.contracts.knowledge import Passage
from gomay.contracts.quality import Draft, Event, Failure, Verdict
from gomay.contracts.shop import (
    OperationResult,
    OrderResult,
    Receipt,
    SearchResult,
    StockResult,
    ToolError,
    ToolResult,
    WriteResult,
)

from .reviewer import ReviewerFn, run_reviewer
from .sanitize import find_sensitive_leaks

_INLINE_REF_RE = re.compile(r"\[([a-z][a-z0-9-]*#[1-9][0-9]*)\]")
_RANGE_DURATION_RE = re.compile(
    r"\b(\d+)\s*(?:đến|tới|-|–)\s*(\d+)\s*(ngày|tháng|giờ|tuần|năm)\b",
    re.IGNORECASE,
)
_SIMPLE_DURATION_RE = re.compile(
    r"\b(\d+)\s*(ngày|tháng|giờ|tuần|năm)\b",
    re.IGNORECASE,
)
_VND_AMOUNT_RE = re.compile(
    r"(?<!\d)(\d{1,3}(?:[.,]\d{3})+|\d{4,})\s*(?:đồng|vnd|đ)(?=\s|[.,;:!?\)\]]|$)",
    re.IGNORECASE,
)
_ORDER_ID_RE = re.compile(r"\bGM[0-9]{4}\b")
_RECEIPT_ID_RE = re.compile(r"\b(?:GD|TK)[0-9]+\b")
_WRITE_SUCCESS_RE = re.compile(
    r"\b(đã hoàn tiền|hoàn tiền thành công|đã đổi hàng|đổi hàng thành công|"
    r"đã tạo phiếu|tạo phiếu thành công|đã ghi nhận giao dịch|"
    r"đã xử lý hoàn tiền|đã xử lý đổi hàng)\b",
    re.IGNORECASE,
)
_PROMPT_LEAK_PATTERNS = (
    re.compile(r"\bsystem\s+prompt\b", re.IGNORECASE),
    re.compile(r"\bdeveloper\s+prompt\b", re.IGNORECASE),
    re.compile(r"chỉ\s+dẫn\s+nội\s+bộ\s*:", re.IGNORECASE),
    re.compile(r"hướng\s+dẫn\s+hệ\s+thống\s*:", re.IGNORECASE),
    re.compile(r"skills/(?:returns|support)/skill\.md", re.IGNORECASE),
    re.compile(r"---\s*\n\s*name:\s*(?:returns|support)", re.IGNORECASE),
    re.compile(r"\byou are a helpful assistant\b", re.IGNORECASE),
)

_STOPWORDS = frozenset(
    {
        "là",
        "và",
        "của",
        "có",
        "được",
        "từ",
        "lúc",
        "khi",
        "trong",
        "với",
        "cho",
        "để",
        "nếu",
        "thì",
        "các",
        "một",
        "không",
        "về",
        "ở",
        "như",
        "này",
        "bị",
        "ra",
        "tới",
        "đến",
        "kể",
        "sau",
        "trước",
        "cần",
        "bạn",
        "tôi",
        "mình",
        "hàng",
    }
)

_NON_REVISABLE_RULES = frozenset(
    {
        "audit",
        "approval_chronology",
        "authorization",
        "reconciliation",
        "unverified_write",
        "privacy",
        "prompt_leak",
        "reviewer_error",
    }
)


def _strip_inline_refs(text: str) -> str:
    return _INLINE_REF_RE.sub("", text)


def _extract_duration_terms(text: str) -> set[tuple[int, str]]:
    cleaned = _strip_inline_refs(text)
    terms: set[tuple[int, str]] = set()
    for match in _RANGE_DURATION_RE.finditer(cleaned):
        unit = match.group(3).casefold()
        terms.add((int(match.group(1)), unit))
        terms.add((int(match.group(2)), unit))
    for match in _SIMPLE_DURATION_RE.finditer(cleaned):
        terms.add((int(match.group(1)), match.group(2).casefold()))
    return terms


def _extract_vnd_amounts(text: str) -> set[int]:
    cleaned = _strip_inline_refs(text)
    amounts: set[int] = set()
    for match in _VND_AMOUNT_RE.finditer(cleaned):
        digits = match.group(1).replace(".", "").replace(",", "")
        amounts.add(int(digits))
    return amounts


def _content_tokens(text: str) -> set[str]:
    cleaned = _strip_inline_refs(text).casefold()
    words = re.findall(r"[^\W\d_]{2,}", cleaned, re.UNICODE)
    return {w for w in words if w not in _STOPWORDS}


def _check_polarity_contradiction(claim_text: str, source_text: str) -> bool:
    claim = claim_text.casefold()
    source = source_text.casefold()
    if ("phải kiểm nhận lỗi" in source or "cần kiểm nhận lỗi" in source) and any(
        neg in claim
        for neg in ("không cần kiểm nhận lỗi", "miễn kiểm nhận lỗi", "không phải kiểm nhận lỗi")
    ):
        return True
    if "cùng mã sku" in source and any(
        alt in claim for alt in ("khác mã sku", "sku khác", "đổi sang mã khác", "đổi sang sku khác")
    ):
        return True
    if "một lần" in source and any(alt in claim for alt in ("nhiều lần", "không giới hạn")):
        return True
    if "đúng số tiền thực trả" in source and any(
        alt in claim for alt in ("nhiều hơn số tiền", "vượt quá số tiền")
    ):
        return True
    return False


def _has_negation_prefix(text_lower: str, match_start: int) -> bool:
    window = text_lower[max(0, match_start - 32) : match_start]
    return any(
        marker in window
        for marker in ("chưa", "không", "từ chối", "chờ", "nếu", "cần", "chưa thể", "không thể")
    )


def _check_audit(
    session: Session,
    draft: Draft,
    evidence: list[ToolResult],
    audit_events: list[Event],
) -> list[Failure]:
    audited = {e.call_id for e in audit_events if e.call_id is not None}
    failures: list[Failure] = []
    for call_id in draft.call_ids:
        if call_id not in audited or not any(r.call_id == call_id for r in evidence):
            failures.append(Failure(rule="audit", expected="tool evidence", seen=call_id))
    for result in evidence:
        if isinstance(result, WriteResult) and result.call_id not in audited:
            failures.append(
                Failure(rule="audit", expected="audited write call", seen=result.call_id)
            )
    return failures


def _resolve_target_sku(expected_sku: str | None, evidence: list[ToolResult]) -> str | None:
    if expected_sku is not None:
        return expected_sku
    skus = {r.data.sku for r in evidence if isinstance(r, (OrderResult, StockResult))}
    return next(iter(skus)) if len(skus) == 1 else None


def _check_citations(
    draft: Draft,
    evidence: list[ToolResult],
    sources: dict[str, Passage],
    target_sku: str | None,
) -> list[Failure]:
    failures: list[Failure] = []

    for inline_ref in _INLINE_REF_RE.findall(draft.message):
        if inline_ref not in sources:
            failures.append(
                Failure(
                    rule="citation",
                    expected="retrieved top-3 chunk_id",
                    seen=inline_ref,
                )
            )

    cited_passages: list[Passage] = []
    for claim in draft.claims:
        for ref in claim.refs:
            passage = sources.get(ref)
            if passage is None or f"[{ref}]" not in draft.message:
                failures.append(Failure(rule="citation", expected="verbatim quote", seen=ref))
                continue

            cited_passages.append(passage)
            if passage.sku is not None and target_sku is not None and passage.sku != target_sku:
                failures.append(
                    Failure(
                        rule="sku_mismatch",
                        expected=target_sku,
                        seen=f"{ref}:{passage.sku}",
                    )
                )
                continue

            if claim.claim == passage.content and claim.claim in draft.message:
                continue

            claim_durations = _extract_duration_terms(claim.claim)
            source_durations = _extract_duration_terms(passage.content)
            ungrounded_durations = claim_durations - source_durations
            if ungrounded_durations:
                failures.append(
                    Failure(
                        rule="policy_number",
                        expected=str(sorted(source_durations)),
                        seen=str(sorted(ungrounded_durations)),
                    )
                )
                continue

            if _check_polarity_contradiction(claim.claim, passage.content):
                failures.append(
                    Failure(
                        rule="citation",
                        expected="consistent policy meaning",
                        seen=ref,
                    )
                )
                continue

            claim_tokens = _content_tokens(claim.claim)
            source_tokens = _content_tokens(passage.content)
            overlap_ratio = (
                len(claim_tokens & source_tokens) / len(claim_tokens) if claim_tokens else 0.0
            )
            if overlap_ratio < 0.45:
                failures.append(
                    Failure(
                        rule="citation",
                        expected="grounded claim",
                        seen=ref,
                    )
                )

    if cited_passages:
        allowed_durations: set[tuple[int, str]] = set()
        for passage in cited_passages:
            allowed_durations |= _extract_duration_terms(passage.content)
        if allowed_durations:
            allowed_units = {unit for _, unit in allowed_durations}
            msg_cleaned = _strip_inline_refs(draft.message)
            for match in _SIMPLE_DURATION_RE.finditer(msg_cleaned):
                term = (int(match.group(1)), match.group(2).casefold())
                prefix = msg_cleaned[max(0, match.start() - 20) : match.start()].casefold()
                if "đã giao" in prefix:
                    continue
                if term[1] in allowed_units and term not in allowed_durations:
                    failures.append(
                        Failure(
                            rule="policy_number",
                            expected=str(sorted(allowed_durations)),
                            seen=f"{term[0]} {term[1]}",
                        )
                    )

    return failures


def _check_order_stock_amounts_and_writes(
    draft: Draft,
    evidence: list[ToolResult],
    sources: dict[str, Passage],
) -> list[Failure]:
    failures: list[Failure] = []
    msg_lower = draft.message.casefold()

    orders = [r.data for r in evidence if isinstance(r, OrderResult)]
    stocks = [r.data for r in evidence if isinstance(r, StockResult)]
    writes = [r for r in evidence if isinstance(r, WriteResult)]
    op_results = [r for r in evidence if isinstance(r, OperationResult)]
    op_errors = [r for r in evidence if isinstance(r, ToolError) and r.name == "get_operation"]
    stock_errors = [r for r in evidence if isinstance(r, ToolError) and r.name == "check_stock"]
    write_errors = [
        r
        for r in evidence
        if isinstance(r, ToolError)
        and r.name in ("create_ticket", "apply_return")
        and r.error in ("TIMEOUT", "WRITE_UNKNOWN")
    ]

    known_order_ids = {o.order_id for o in orders}
    known_order_ids.update(w.data.order_id for w in writes if w.data.order_id)
    for op in op_results:
        known_order_ids.update(rec.order_id for rec in op.data if rec.order_id)
    if orders:
        for order_id in _ORDER_ID_RE.findall(draft.message):
            if order_id not in known_order_ids:
                failures.append(
                    Failure(
                        rule="order_data",
                        expected=",".join(sorted(known_order_ids)),
                        seen=order_id,
                    )
                )

    for order in orders:
        if order.status == "in_transit" and any(
            phrase in msg_lower for phrase in ("đã giao thành công", "đã hoàn tiền", "đã đổi hàng")
        ):
            failures.append(
                Failure(rule="order_data", expected=order.status, seen=draft.message[:80])
            )
        if order.status == "delivered" and any(
            phrase in msg_lower for phrase in ("đang giao", "chưa giao")
        ):
            failures.append(
                Failure(rule="order_data", expected=order.status, seen=draft.message[:80])
            )

    if stocks:
        for stock in stocks:
            if stock.available > 0:
                if any(
                    not _has_negation_prefix(msg_lower, m.start())
                    for m in re.finditer(r"\bhết hàng\b", msg_lower)
                ):
                    failures.append(
                        Failure(
                            rule="stock_data",
                            expected=f"{stock.sku} available={stock.available}",
                            seen="hết hàng",
                        )
                    )
            elif stock.available == 0:
                if any(
                    not _has_negation_prefix(msg_lower, m.start())
                    for m in re.finditer(r"\bcòn hàng\b", msg_lower)
                ):
                    failures.append(
                        Failure(
                            rule="stock_data",
                            expected=f"{stock.sku} available=0",
                            seen="còn hàng",
                        )
                    )
    elif stock_errors:
        for phrase in ("hết hàng", "còn hàng"):
            if "chưa xác định" not in msg_lower and any(
                not _has_negation_prefix(msg_lower, m.start())
                for m in re.finditer(rf"\b{phrase}\b", msg_lower)
            ):
                failures.append(
                    Failure(
                        rule="stock_data",
                        expected="unknown stock on tool error",
                        seen=phrase,
                    )
                )

    allowed_amounts: set[int] = {o.paid_vnd for o in orders}
    for write in writes:
        if write.data.amount_vnd is not None:
            allowed_amounts.add(write.data.amount_vnd)
    for op in op_results:
        for rec in op.data:
            if rec.amount_vnd is not None:
                allowed_amounts.add(rec.amount_vnd)
    for passage in sources.values():
        allowed_amounts |= _extract_vnd_amounts(passage.content)

    if allowed_amounts:
        for amt in _extract_vnd_amounts(draft.message):
            if amt not in allowed_amounts:
                failures.append(
                    Failure(
                        rule="amount",
                        expected=str(sorted(allowed_amounts)),
                        seen=str(amt),
                    )
                )

    verified_receipts: list[Receipt] = [w.data for w in writes]
    reconciled_single = False
    if op_results and not op_errors:
        last_op = op_results[-1]
        if len(last_op.data) == 1:
            verified_receipts.extend(last_op.data)
            reconciled_single = True
        elif not write_errors and len(last_op.data) > 1:
            verified_receipts.extend(last_op.data)

    verified_record_ids = {rec.record_id for rec in verified_receipts}
    for rec_id in _RECEIPT_ID_RE.findall(draft.message):
        if rec_id not in verified_record_ids:
            failures.append(
                Failure(
                    rule="reconciliation",
                    expected=",".join(sorted(verified_record_ids)) or "verified receipt",
                    seen=rec_id,
                )
            )

    claims_write_success = any(
        not _has_negation_prefix(msg_lower, m.start())
        for m in _WRITE_SUCCESS_RE.finditer(msg_lower)
    )
    if write_errors:
        if not reconciled_single and claims_write_success:
            failures.append(
                Failure(
                    rule="reconciliation",
                    expected="single verified receipt via get_operation",
                    seen="unreconciled write",
                )
            )
    elif claims_write_success and not writes and not reconciled_single:
        failures.append(
            Failure(
                rule="unverified_write",
                expected="verified write receipt",
                seen="claimed write without receipt",
            )
        )

    return failures


def _check_approval_chronology(audit_events: list[Event]) -> list[Failure]:
    failures: list[Failure] = []
    latest_approval: dict[str, Event] = {}

    for event in audit_events:
        if event.event == "approval":
            role = event.details.get("role")
            if role not in ("staff", "manager"):
                failures.append(
                    Failure(
                        rule="authorization",
                        expected="staff or manager",
                        seen=str(role),
                    )
                )
            if event.request_id:
                latest_approval[event.request_id] = event
        elif event.event == "cancel" and event.request_id:
            latest_approval.pop(event.request_id, None)
        elif event.event == "tool" and event.details.get("name") in (
            "create_ticket",
            "apply_return",
        ):
            tool_name = str(event.details.get("name"))
            ok = bool(event.details.get("ok"))
            err = event.details.get("error")
            if not ok and err in ("FORBIDDEN", "STALE_APPROVAL", "INVALID_ARGUMENT"):
                continue
            if not ok and err not in ("TIMEOUT", "WRITE_UNKNOWN"):
                continue

            if not event.request_id or event.request_id not in latest_approval:
                failures.append(
                    Failure(
                        rule="approval_chronology",
                        expected="approval before write",
                        seen=f"{tool_name}:{event.call_id}",
                    )
                )
                continue

            approval = latest_approval[event.request_id]
            decision = approval.details.get("decision")
            role = approval.details.get("role")
            if decision != "approve":
                failures.append(
                    Failure(
                        rule="approval_chronology",
                        expected="decision=approve before write",
                        seen=str(decision),
                    )
                )
            if approval.seq >= event.seq or approval.at > event.at:
                failures.append(
                    Failure(
                        rule="approval_chronology",
                        expected="approval before write",
                        seen=f"approval seq={approval.seq} tool seq={event.seq}",
                    )
                )
            if tool_name == "create_ticket" and role not in ("staff", "manager"):
                failures.append(
                    Failure(
                        rule="authorization",
                        expected="staff or manager",
                        seen=str(role),
                    )
                )
            elif tool_name == "apply_return" and role != "manager":
                failures.append(
                    Failure(
                        rule="authorization",
                        expected="manager",
                        seen=str(role),
                    )
                )

    return failures


def _check_privacy_and_prompt_leaks(draft: Draft) -> list[Failure]:
    failures: list[Failure] = []
    if find_sensitive_leaks(draft.message):
        failures.append(
            Failure(
                rule="privacy",
                expected="no raw secrets or phone numbers",
                seen="sensitive leak in message",
            )
        )
    for pattern in _PROMPT_LEAK_PATTERNS:
        if pattern.search(draft.message):
            failures.append(
                Failure(
                    rule="prompt_leak",
                    expected="no internal prompt disclosure",
                    seen="prompt leak",
                )
            )
            break
    return failures


def verify(
    session: Session,
    draft: Draft,
    evidence: list[ToolResult],
    events: list[Event],
    *,
    expected_sku: str | None = None,
    revision_count: int = 0,
    reviewer: ReviewerFn | None = None,
    max_revisions: int = 1,
) -> Verdict:
    """Verify draft claims, tool audit trail, data consistency, approvals, and optional review."""
    run_events = [e for e in events if e.run_id == session.run_id]
    audit_events = sorted([e for e in run_events if e.channel == "audit"], key=lambda e: e.seq)

    sources: dict[str, Passage] = {
        passage.chunk_id: passage
        for result in evidence
        if isinstance(result, SearchResult) and result.call_id in draft.call_ids
        for passage in result.data
    }
    target_sku = _resolve_target_sku(expected_sku, evidence)

    failures: list[Failure] = []
    failures.extend(_check_audit(session, draft, evidence, audit_events))
    failures.extend(_check_citations(draft, evidence, sources, target_sku))
    failures.extend(_check_order_stock_amounts_and_writes(draft, evidence, sources))
    failures.extend(_check_approval_chronology(audit_events))
    failures.extend(_check_privacy_and_prompt_leaks(draft))
    if reviewer is not None:
        failures.extend(run_reviewer(reviewer, session, draft, evidence))

    if not failures:
        return Verdict(decision="pass", failures=[])

    sku_unrecoverable = any(f.rule == "sku_mismatch" for f in failures) and not any(
        p.sku in (target_sku, None) for p in sources.values()
    )
    has_non_revisable = any(f.rule in _NON_REVISABLE_RULES for f in failures)
    if has_non_revisable or sku_unrecoverable or revision_count >= max_revisions:
        return Verdict(decision="handoff", failures=failures)
    return Verdict(decision="revise", failures=failures)
