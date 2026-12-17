"""Small local v1 fixture for exercising the approval CLI before C2/C3 are available.

Only simulated requests and receipts live in the agent's local database. The demo
gateway still owns read access to the three orders from data/shop/demo.json.
"""

import sqlite3
from datetime import datetime, timedelta

from gomay.contracts.agent import Session
from gomay.contracts.quality import Event
from gomay.contracts.shop import (
    Approval,
    OperationCall,
    OperationResult,
    Proposal,
    Receipt,
    ReturnCall,
    TicketCall,
    ToolCall,
    ToolError,
    ToolResult,
    WriteCall,
    WriteResult,
)
from gomay.shop.gateway import Gateway

PEOPLE = {"S01": "staff", "M01": "manager"}


def error(call, code):
    return ToolError(
        call_id=call.call_id,
        name=call.name,
        error=code,
        hint="Vui lòng kiểm tra lại đơn, quyền và yêu cầu.",
    )


class SampleShop:
    def __init__(self, gateway: Gateway, db: sqlite3.Connection):
        self.gateway = gateway
        self.db = db
        db.execute("""CREATE TABLE IF NOT EXISTS sample_requests (
            id INTEGER PRIMARY KEY, proposal TEXT, decision TEXT, receipt TEXT,
            cancelled INTEGER DEFAULT 0
        )""")
        self.initial_inventory = gateway.data["inventory"].copy()
        self.initial_orders = [row.copy() for row in gateway.data["orders"]]

    def _refresh(self):
        """Rebuild the tiny fixture from committed receipts, including after restart."""
        inventory = self.initial_inventory.copy()
        orders = {o["order_id"]: o.copy() for o in self.initial_orders}
        for (raw,) in self.db.execute(
            "SELECT receipt FROM sample_requests WHERE receipt IS NOT NULL"
        ):
            receipt = Receipt.model_validate_json(raw)
            if receipt.action == "ticket":
                continue
            order = orders[receipt.order_id]
            order["version"] += 1
            order["status"] = "refunded" if receipt.action == "refund" else "exchanged"
            if receipt.action == "exchange":
                inventory[receipt.sku] -= 1
        self.gateway.data = {"inventory": inventory, "orders": list(orders.values())}

    def _eligible(self, session, call):
        self._refresh()
        order = next(
            (
                o
                for o in self.gateway.data["orders"]
                if o["order_id"] == call.args.order_id and o["customer_id"] == session.customer_id
            ),
            None,
        )
        if not order or isinstance(call, TicketCall):
            return order
        age = (
            session.as_of - datetime.fromisoformat(order["delivered_at"])
            if order["delivered_at"]
            else None
        )
        if (
            order["status"] != "delivered"
            or not order["defect_confirmed"]
            or age is None
            or not timedelta(0) <= age <= timedelta(days=7)
        ):
            return None
        if call.args.action == "refund":
            return order if call.args.amount_vnd == order["paid_vnd"] else None
        sku = order["sku"]
        return order if call.args.sku == sku and self.gateway.data["inventory"][sku] > 0 else None

    def propose(
        self, session: Session, call: WriteCall, evidence: list[ToolResult]
    ) -> Proposal | ToolError:
        order = self._eligible(session, call)
        if not order:
            return error(call, "FORBIDDEN")
        refs = []
        if isinstance(call, ReturnCall):
            refs = [
                "doi-tra#1",
                "doi-tra#2",
                "hoan-tien#1" if call.args.action == "refund" else "doi-tra#3",
            ]
        with self.db:
            number = self.db.execute("INSERT INTO sample_requests DEFAULT VALUES").lastrowid
            proposal = Proposal(
                request_id=f"R{number + 23}",
                session=session,
                write=call,
                order_version=order["version"],
                policy_refs=refs,
                policy_version="v1",
            )
            self.db.execute(
                "UPDATE sample_requests SET proposal=? WHERE id=?",
                (proposal.model_dump_json(), number),
            )
        return proposal

    def cancel(self, request_id):
        with self.db:
            cancelled = self.db.execute(
                """UPDATE sample_requests SET cancelled=1 WHERE json_extract(proposal,'$.request_id')=?
                   AND (decision IS NULL OR json_extract(decision, '$.decision')='revise')""",
                (request_id,),
            )
            if not cancelled.rowcount:
                raise ValueError("Phiếu đã có quyết định.")

    def decision(self, request_id: str) -> Approval | None:
        row = self._request(request_id)
        return Approval.model_validate_json(row[2]) if row and row[2] else None

    def _request(self, request_id):
        return self.db.execute(
            "SELECT id,proposal,decision,receipt FROM sample_requests WHERE json_extract(proposal,'$.request_id')=? AND cancelled=0",
            (request_id,),
        ).fetchone()

    def record_decision(self, session: Session, approval: Approval):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self._request(approval.request_id)
            if not row:
                raise ValueError("Phiếu không còn hiệu lực.")
            proposal = Proposal.model_validate_json(row[1])
            if (
                session != proposal.session
                or approval.thread_id != session.thread_id
                or PEOPLE.get(approval.actor_id) != approval.role
                or approval.at < session.as_of
                or (isinstance(proposal.write, ReturnCall) and approval.role != "manager")
                or (row[2] and Approval.model_validate_json(row[2]) != approval)
            ):
                raise ValueError("Quyết định không hợp lệ.")
            self.db.execute(
                "UPDATE sample_requests SET decision=? WHERE id=?",
                (approval.model_dump_json(), row[0]),
            )

    def dispatch(
        self, session: Session, call: ToolCall, proposal=None, approval=None
    ) -> ToolResult:
        if isinstance(call, OperationCall):
            request_id = call.args.request_id
            row = self._request(request_id)
            if (
                not row
                or Proposal.model_validate_json(row[1]).session.customer_id != session.customer_id
            ):
                result = error(call, "FORBIDDEN")
            else:
                data = [Receipt.model_validate_json(row[3])] if row[3] else []
                result = OperationResult(call_id=call.call_id, data=data)
        elif isinstance(call, (TicketCall, ReturnCall)):
            request_id = proposal.request_id if proposal else None
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                result = self._write(session, call, proposal, approval)
        else:
            self._refresh()
            return self.gateway.dispatch(session, call)
        self.gateway.emit(
            Event(
                run_id=session.run_id,
                seq=1,
                at=session.as_of,
                channel="audit",
                event="tool",
                call_id=call.call_id,
                request_id=request_id,
                actor_id="gateway",
                details={
                    "name": call.name,
                    "ok": result.ok,
                    "error": None if result.ok else result.error,
                },
            )
        )
        return result

    def _write(self, session, call, proposal, approval):
        if not proposal or not approval or approval.decision != "approve":
            return error(call, "FORBIDDEN")
        row = self._request(proposal.request_id)
        if (
            not row
            or not row[2]
            or Approval.model_validate_json(row[2]) != approval
            or Proposal.model_validate_json(row[1]) != proposal
            or call.args != proposal.write.args
            or session.model_copy(update={"as_of": proposal.session.as_of}) != proposal.session
        ):
            return error(call, "FORBIDDEN")
        if row[3]:
            receipt = Receipt.model_validate_json(row[3])
        else:
            order = self._eligible(session, call)
            if not order or order["version"] != proposal.order_version:
                return error(call, "STALE_APPROVAL")
            ticket = isinstance(call, TicketCall)
            receipt = Receipt(
                request_id=proposal.request_id,
                record_id=("TK" if ticket else "GD") + proposal.request_id[1:],
                order_id=call.args.order_id,
                action="ticket" if ticket else call.args.action,
                amount_vnd=None if ticket else call.args.amount_vnd,
                sku=None if ticket else call.args.sku,
            )
            self.db.execute(
                "UPDATE sample_requests SET receipt=? WHERE id=?",
                (receipt.model_dump_json(), row[0]),
            )
        return WriteResult(call_id=call.call_id, name=call.name, data=receipt)
