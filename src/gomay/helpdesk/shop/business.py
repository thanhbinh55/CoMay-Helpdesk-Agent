"""Shop invariants. Every decision and write runs under the store's write lock."""

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from gomay.contracts.agent import Session
from gomay.contracts.shop import (
    Approval,
    Order,
    OrderResult,
    Proposal,
    Receipt,
    ReturnCall,
    SearchResult,
    StockResult,
    TicketCall,
    ToolResult,
    WriteCall,
)
from gomay.knowledge import safety
from gomay.knowledge.rules import RETURN_RULES

from .store import order_data

STAFF_FILE = Path(__file__).resolve().parents[4] / "data/helpdesk/staff.json"


def staff_directory() -> dict:
    return json.loads(STAFF_FILE.read_text(encoding="utf-8"))


class Refused(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def owned_order(db: sqlite3.Connection, session: Session, order_id: str) -> tuple[Order, bool]:
    row = db.execute(
        "SELECT * FROM orders WHERE order_id=? AND customer_id=?",
        (order_id, session.customer_id),
    ).fetchone()
    if not row:
        raise Refused("ORDER_UNAVAILABLE")
    return order_data(row), row["untrusted_note"] is not None


def stock(db: sqlite3.Connection, sku: str) -> int:
    row = db.execute("SELECT available FROM inventory WHERE sku=?", (sku,)).fetchone()
    if not row:
        raise Refused("NOT_FOUND")
    return row[0]


def proposal(db: sqlite3.Connection, request_id: str) -> Proposal | None:
    row = db.execute(
        "SELECT body FROM proposals WHERE request_id=? AND cancelled=0", (request_id,)
    ).fetchone()
    return Proposal.model_validate_json(row[0]) if row else None


def decision(db: sqlite3.Connection, request_id: str) -> Approval | None:
    row = db.execute("SELECT body FROM decisions WHERE request_id=?", (request_id,)).fetchone()
    return Approval.model_validate_json(row[0]) if row else None


def operation(db: sqlite3.Connection, session: Session, request_id: str) -> Receipt | None:
    row = db.execute(
        "SELECT receipt FROM operations WHERE request_id=? AND customer_id=?",
        (request_id, session.customer_id),
    ).fetchone()
    return Receipt.model_validate_json(row[0]) if row else None


def check_actor(session: Session, plan: Proposal, approval: Approval) -> None:
    # The staff channel authenticates the actor. Bind its decision to the original run.
    if (
        session.customer_id != plan.session.customer_id
        or session.run_id != plan.session.run_id
        or session.thread_id != plan.session.thread_id
        or approval.thread_id != session.thread_id
        or approval.request_id != plan.request_id
        or approval.at < plan.session.as_of
        or staff_directory().get(approval.actor_id, {}).get("role") != approval.role
        or approval.actor_id == session.customer_id
        or (isinstance(plan.write, ReturnCall) and approval.role != RETURN_RULES.approver_role)
    ):
        raise Refused("FORBIDDEN")


def record_decision(db: sqlite3.Connection, session: Session, approval: Approval) -> None:
    plan = proposal(db, approval.request_id)
    if not plan:
        raise Refused("STALE_APPROVAL")
    check_actor(session, plan, approval)
    existing = decision(db, approval.request_id)
    if existing and existing != approval:
        raise Refused("STALE_APPROVAL")
    if not existing:
        db.execute(
            "INSERT INTO decisions VALUES (?, ?)", (plan.request_id, approval.model_dump_json())
        )


def _check_business(
    db: sqlite3.Connection, session: Session, call: WriteCall, at: datetime, *, writing: bool
) -> tuple[Order | None, list[str]]:
    args = call.args
    order = owned_order(db, session, args.order_id)[0] if args.order_id else None
    if isinstance(call, TicketCall):
        subject = call.args.subject
        if not subject.strip() or safety.find_private(subject) or safety.find_instruction(subject):
            raise Refused("INVALID_ARGUMENT")
        return order, []

    invalid = "STALE_APPROVAL" if writing else "FORBIDDEN"
    rules = RETURN_RULES
    if (
        not order
        or order.status != "delivered"
        or (rules.needs_confirmed_defect and not order.defect_confirmed)
        or not rules.within_window(order.delivered_at, at)
    ):
        raise Refused(invalid)
    if args.action == "exchange":
        if rules.same_sku_only and args.sku != order.sku:
            raise Refused("STALE_APPROVAL" if writing else "INVALID_ARGUMENT")
        if stock(db, args.sku) <= 0:
            raise Refused(invalid)
        return order, list(rules.exchange_refs)
    if rules.refund_full_paid_amount and args.amount_vnd != order.paid_vnd:
        raise Refused("STALE_APPROVAL" if writing else "INVALID_ARGUMENT")
    return order, list(rules.refund_refs)


def _state(
    db: sqlite3.Connection, call: WriteCall, order: Order | None
) -> tuple[str | None, int | None]:
    # Capture stock and non-versioned changes without extending the public Proposal.
    count = None
    if isinstance(call, ReturnCall) and call.args.action == "exchange":
        count = stock(db, call.args.sku)
    return order.model_dump_json() if order else None, count


def _check_freeze(db: sqlite3.Connection, session: Session) -> None:
    if db.execute(
        """SELECT 1 FROM operations, settings
                     WHERE customer_id=? AND fault='unknown_operation' LIMIT 1""",
        (session.customer_id,),
    ).fetchone():
        raise Refused("WRITE_UNKNOWN")


def propose(
    db: sqlite3.Connection, session: Session, call: WriteCall, evidence: list[ToolResult]
) -> Proposal:
    _check_freeze(db, session)
    order, refs = _check_business(db, session, call, session.as_of, writing=False)
    # Retrieval may be partial. The authoritative checks above never rely on model evidence.
    for result in evidence:
        if (
            isinstance(result, OrderResult)
            and order
            and result.data.order_id == order.order_id
            and result.data != order
        ):
            raise Refused("STALE_APPROVAL")
        if isinstance(result, SearchResult) and any(
            p.chunk_id in refs and p.version != RETURN_RULES.version for p in result.data
        ):
            raise Refused("STALE_APPROVAL")
        if (
            isinstance(result, StockResult)
            and isinstance(call, ReturnCall)
            and call.args.sku == result.data.sku
            and result.data.available != stock(db, result.data.sku)
        ):
            raise Refused("STALE_APPROVAL")

    number = db.execute(
        "UPDATE settings SET last_request=last_request+1 RETURNING last_request"
    ).fetchone()[0]
    plan = Proposal(
        request_id=f"R{number}",
        session=session,
        write=call,
        order_version=order.version if order else None,
        policy_refs=refs,
        policy_version=RETURN_RULES.version,
    )
    db.execute(
        """INSERT INTO proposals (request_id, body, order_at_proposal, stock_at_proposal)
           VALUES (?, ?, ?, ?)""",
        (plan.request_id, plan.model_dump_json(), *_state(db, call, order)),
    )
    return plan


def write(
    db: sqlite3.Connection,
    session: Session,
    call: WriteCall,
    plan: Proposal | None,
    approval: Approval | None,
) -> tuple[Receipt, bool]:
    if not plan or not approval:
        raise Refused("FORBIDDEN")
    saved = proposal(db, plan.request_id)
    if (
        saved is None
        or saved != plan
        or saved.write.name != call.name
        or saved.write.args != call.args
    ):
        raise Refused("STALE_APPROVAL")
    check_actor(session, saved, approval)
    if approval.decision != "approve" or decision(db, saved.request_id) != approval:
        raise Refused("FORBIDDEN")
    _check_freeze(db, session)
    # A replay must not re-evaluate the state changed by its own commit.
    if previous := operation(db, session, saved.request_id):
        return previous, False

    order, refs = _check_business(db, session, call, max(session.as_of, approval.at), writing=True)
    original = db.execute(
        "SELECT order_at_proposal, stock_at_proposal FROM proposals WHERE request_id=?",
        (saved.request_id,),
    ).fetchone()
    if (
        saved.order_version != (order.version if order else None)
        or tuple(original) != _state(db, call, order)
        or saved.policy_version != RETURN_RULES.version
        or saved.policy_refs != refs
    ):
        raise Refused("STALE_APPROVAL")

    number = saved.request_id[1:]
    if isinstance(call, TicketCall):
        receipt = Receipt(
            request_id=saved.request_id,
            record_id=f"TK{number}",
            action="ticket",
            order_id=call.args.order_id,
            sku=None,
            amount_vnd=None,
        )
        db.execute(
            "INSERT INTO tickets VALUES (?, ?, ?, ?, ?)",
            (
                receipt.record_id,
                saved.request_id,
                session.customer_id,
                call.args.order_id,
                call.args.subject,
            ),
        )
    else:
        args = call.args
        if args.action == "exchange":
            db.execute("UPDATE inventory SET available=available-1 WHERE sku=?", (args.sku,))
        status = "exchanged" if args.action == "exchange" else "refunded"
        db.execute(
            "UPDATE orders SET status=?, version=version+1 WHERE order_id=?",
            (status, args.order_id),
        )
        receipt = Receipt(request_id=saved.request_id, record_id=f"GD{number}", **args.model_dump())

    db.execute(
        "INSERT INTO operations VALUES (?, ?, ?, ?)",
        (saved.request_id, session.customer_id, receipt.record_id, receipt.model_dump_json()),
    )
    return receipt, True
