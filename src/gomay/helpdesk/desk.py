"""The staff desk: cases the agent could not finish, and who is handling them (F10, X05).

A thread with an open case gets no automatic answers once a person has taken it. That rule is checked by
`HelpdeskAgent` from this table, so it survives restarts.
"""

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path

from gomay.contracts.agent import Session
from gomay.harness.privacy import redact, scrub
from gomay.quality.sanitize import sanitize_details


@dataclass(frozen=True)
class Case:
    case_id: str
    customer_id: str
    thread_id: str
    run_id: str
    status: str  # HUMAN_PENDING, HUMAN_ACTIVE or RESOLVED
    reason: str
    summary: str
    opened_at: str
    details: dict = field(default_factory=dict)
    assigned_to: str | None = None


class DeskError(ValueError):
    pass


class StaffDesk:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._memory = (
            sqlite3.connect(":memory:", check_same_thread=False)
            if str(path) == ":memory:"
            else None
        )
        if self._memory is None:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.path.touch(mode=0o600)
        with self._write() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS cases (
                    id INTEGER PRIMARY KEY, customer_id TEXT, thread_id TEXT, run_id TEXT, status TEXT,
                    reason TEXT, summary TEXT, opened_at TEXT, details TEXT, assigned_to TEXT)"""
            )
            db.execute(
                """CREATE UNIQUE INDEX IF NOT EXISTS open_case ON cases (customer_id, thread_id)
                   WHERE status != 'RESOLVED'"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS replies (
                    id INTEGER PRIMARY KEY, case_id INTEGER REFERENCES cases(id), staff TEXT, text TEXT,
                    seen INTEGER NOT NULL DEFAULT 0)"""
            )

            db.execute("""CREATE TABLE IF NOT EXISTS notes(
                id INTEGER PRIMARY KEY, case_id INTEGER REFERENCES cases(id),staff TEXT,body TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        source = (
            nullcontext(self._memory)
            if self._memory is not None
            else closing(sqlite3.connect(self.path, timeout=10))
        )
        with self._lock, source as db, db:
            db.row_factory = sqlite3.Row
            # Ownership and unread checks must stay valid until their updates commit.
            db.execute("BEGIN IMMEDIATE")
            yield db

    def open(self, session: Session, reason: str, summary: str, **details) -> Case:
        """One open case per thread. A second problem is added to the first."""
        reason, summary = redact(reason), redact(summary)
        details = sanitize_details(scrub(details))

        with self._write() as db:
            row = self._open_row(db, session)
            if row is None:
                body = json.dumps(details, ensure_ascii=False)
                db.execute(
                    """INSERT INTO cases (customer_id, thread_id, run_id, status, reason, summary, opened_at,
                       details) VALUES (?, ?, ?, 'HUMAN_PENDING', ?, ?, ?, ?)""",
                    (
                        session.customer_id,
                        session.thread_id,
                        session.run_id,
                        reason,
                        summary,
                        session.as_of.isoformat(),
                        body,
                    ),
                )
            else:
                joined = (
                    row["summary"] if summary in row["summary"] else f"{row['summary']}\n{summary}"
                )
                saved = json.loads(row["details"])
                if details.get("request_id"):
                    saved["request_id"] = details["request_id"]
                if details.get("failures"):
                    failures = saved.setdefault("failures", [])
                    for issue in details["failures"]:
                        if issue not in failures:
                            failures.append(issue)
                db.execute(
                    "UPDATE cases SET summary=?, details=? WHERE id=?",
                    (joined, json.dumps(saved, ensure_ascii=False), row["id"]),
                )
            return _case(self._open_row(db, session))

    def current(self, session: Session) -> Case | None:
        with self._write() as db:
            row = self._open_row(db, session)
            return _case(row) if row else None

    def unsettled_request(self, customer_id: str) -> str | None:
        """A write with an unknown outcome freezes further writes for this customer, on any thread."""
        with self._write() as db:
            rows = db.execute(
                "SELECT details FROM cases WHERE customer_id=? AND status != 'RESOLVED'",
                (customer_id,),
            )
            found = [json.loads(row["details"]).get("request_id") for row in rows]
        return next((request_id for request_id in found if request_id), None)

    def cases(self, *, include_resolved: bool = False) -> list[Case]:
        with self._write() as db:
            where = "" if include_resolved else "WHERE status != 'RESOLVED'"
            return [_case(r) for r in db.execute(f"SELECT * FROM cases {where} ORDER BY id")]

    def workload(self) -> dict:
        with self._write() as db:
            rows = db.execute("""SELECT status,assigned_to,COUNT(*) AS n FROM cases
                WHERE status!='RESOLVED' GROUP BY status,assigned_to ORDER BY assigned_to""").fetchall()
            return {
                "waiting": sum(r["n"] for r in rows if r["status"] == "HUMAN_PENDING"),
                "active": {r["assigned_to"]: r["n"] for r in rows if r["status"] == "HUMAN_ACTIVE"},
            }

    def next_case(self, staff: str) -> Case | None:
        """Claim the oldest urgent case under the same writer lock."""
        with self._write() as db:
            row = db.execute("""SELECT id FROM cases WHERE status='HUMAN_PENDING'
                ORDER BY (json_extract(details,'$.request_id') IS NULL), id LIMIT 1""").fetchone()
            if row is None:
                return None
            db.execute(
                "UPDATE cases SET status='HUMAN_ACTIVE',assigned_to=? WHERE id=?",
                (_name(staff), row["id"]),
            )
            return self._get(db, f"H{row['id']}")

    def claim(self, case_id: str, staff: str) -> Case:
        """First person wins, so a customer never gets two voices."""
        with self._write() as db:
            changed = db.execute(
                "UPDATE cases SET status='HUMAN_ACTIVE', assigned_to=? WHERE id=? AND status='HUMAN_PENDING'",
                (_name(staff), _number(case_id)),
            ).rowcount
            if not changed:
                raise DeskError(f"Ca {case_id} không còn chờ người nhận.")
            return self._get(db, case_id)

    def reply_history(self, case_id: str, staff: str) -> list[dict]:
        with self._write() as db:
            self._owned(db, case_id, staff)
            return [
                dict(row)
                for row in db.execute(
                    "SELECT staff,text,seen FROM replies WHERE case_id=? ORDER BY id",
                    (_number(case_id),),
                )
            ]

    def add_note(self, case_id: str, staff: str, body: str) -> None:
        body = redact(body.strip())
        if not body or len(body) > 2000 or any(ord(c) < 32 and c not in "\t\n" for c in body):
            raise DeskError("Ghi chú cần từ 1 đến 2.000 ký tự hợp lệ.")
        with self._write() as db:
            self._owned(db, case_id, staff)
            db.execute(
                "INSERT INTO notes(case_id,staff,body) VALUES (?,?,?)",
                (_number(case_id), staff, body),
            )

    def notes(self, case_id: str, staff: str) -> list[dict]:
        with self._write() as db:
            self._owned(db, case_id, staff)
            return [
                dict(r)
                for r in db.execute(
                    "SELECT staff,body,created_at FROM notes WHERE case_id=? ORDER BY id",
                    (_number(case_id),),
                )
            ]

    def transfer(self, case_id: str, staff: str, recipient: str) -> Case:
        """Change ownership in one transaction, without reopening the case."""
        with self._write() as db:
            self._owned(db, case_id, staff)
            if _name(recipient) == staff:
                raise DeskError("Chọn nhân viên khác để bàn giao.")
            db.execute(
                "UPDATE cases SET assigned_to=? WHERE id=?", (_name(recipient), _number(case_id))
            )
            return self._get(db, case_id)

    def release(self, case_id: str, staff: str) -> Case:
        """Return an active case to the shared queue without losing messages."""
        with self._write() as db:
            self._owned(db, case_id, staff)
            db.execute(
                "UPDATE cases SET status='HUMAN_PENDING',assigned_to=NULL WHERE id=?",
                (_number(case_id),),
            )
            return self._get(db, case_id)

    def reply(self, case_id: str, staff: str, text: str) -> None:
        with self._write() as db:
            self._owned(db, case_id, staff)
            if not text.strip():
                raise DeskError("Nội dung trả lời bị trống.")
            if (
                len(text) > 4000
                or redact(text) != text
                or any(ord(c) < 32 and c not in "\n\t" for c in text)
            ):
                raise DeskError(
                    "Hãy loại dữ liệu riêng, ký tự điều khiển hoặc rút gọn câu trả lời."
                )

            db.execute(
                "INSERT INTO replies (case_id, staff, text) VALUES (?, ?, ?)",
                (_number(case_id), staff, text.strip()),
            )

    def reconcile(self, case_id: str, staff: str, shop) -> str:
        """Only confirm a matching ledger entry. This operation never resubmits a write."""
        from gomay.contracts.shop import OperationArgs, OperationCall, OperationResult

        from .shop.business import check_actor, staff_directory
        from .tools import _matches

        with self._write() as db:
            self._owned(db, case_id, staff)
            case = self._get(db, case_id)
        if staff_directory().get(staff, {}).get("role") != "manager":
            raise DeskError("Chỉ quản lý đối soát giao dịch.")
        rid = case.details.get("request_id")
        proposal = shop.proposal(rid) if rid else None
        approval = shop.decision(rid) if proposal else None
        if (
            not approval
            or approval.decision != "approve"
            or (proposal.session.customer_id, proposal.session.thread_id)
            != (case.customer_id, case.thread_id)
        ):
            raise DeskError("Thiếu đề xuất và quyết định hợp lệ của phiên.")
        check_actor(proposal.session, proposal, approval)
        session = proposal.session.model_copy(update={"as_of": approval.at})
        result = shop.dispatch(
            session,
            OperationCall(call_id=f"reconcile-{case_id}-{rid}", args=OperationArgs(request_id=rid)),
        )
        if (
            not isinstance(result, OperationResult)
            or len(result.data) != 1
            or not _matches(result.data[0], proposal)
        ):
            raise DeskError("Chưa xác minh được biên nhận. Vẫn khóa thao tác ghi.")
        record = result.data[0].record_id
        with self._write() as db:
            self._owned(db, case_id, staff)
            details = self._get(db, case_id).details
            if details.pop("request_id", None) != rid:
                raise DeskError("Trạng thái phiếu đã thay đổi.")
            details["reconciled"] = {"request_id": rid, "record_id": record, "actor": staff}
            db.execute(
                "UPDATE cases SET details=? WHERE id=?", (json.dumps(details), _number(case_id))
            )
        return record

    def resolve(self, case_id: str, staff: str) -> Case:
        with self._write() as db:
            self._owned(db, case_id, staff)
            if self._get(db, case_id).details.get("request_id"):
                raise DeskError("Cần đối soát giao dịch trước khi đóng ca.")

            db.execute("UPDATE cases SET status='RESOLVED' WHERE id=?", (_number(case_id),))
            return self._get(db, case_id)

    def unread(self, session: Session, *, mark_seen: bool = True) -> list[tuple[str, str]]:
        """Staff messages the customer has not seen yet, marked as seen."""
        with self._write() as db:
            rows = db.execute(
                """SELECT r.id, r.staff, r.text FROM replies r JOIN cases c ON c.id = r.case_id
                   WHERE c.customer_id=? AND c.thread_id=? AND r.seen=0 ORDER BY r.id""",
                (session.customer_id, session.thread_id),
            ).fetchall()
            if mark_seen:
                db.executemany("UPDATE replies SET seen=1 WHERE id=?", [(r["id"],) for r in rows])
            return [(r["staff"], r["text"]) for r in rows]

    @staticmethod
    def _open_row(db: sqlite3.Connection, session: Session):
        return db.execute(
            "SELECT * FROM cases WHERE customer_id=? AND thread_id=? AND status != 'RESOLVED'",
            (session.customer_id, session.thread_id),
        ).fetchone()

    @staticmethod
    def _get(db: sqlite3.Connection, case_id: str) -> Case:
        row = db.execute("SELECT * FROM cases WHERE id=?", (_number(case_id),)).fetchone()
        if row is None:
            raise DeskError(f"Không có ca {case_id}.")
        return _case(row)

    def _owned(self, db: sqlite3.Connection, case_id: str, staff: str) -> None:
        case = self._get(db, case_id)
        if case.status != "HUMAN_ACTIVE" or case.assigned_to != staff:
            raise DeskError(f"Ca {case_id} không do {staff} phụ trách.")


def _name(staff: str) -> str:
    if not staff.strip():
        raise DeskError("Thiếu mã nhân viên.")
    return staff.strip()


def _number(case_id: str) -> int:
    digits = case_id.removeprefix("H")
    if (
        not digits.isascii()
        or not digits.isdecimal()
        or digits.startswith("0")
        or len(digits) > 19
        or int(digits) > 2**63 - 1
    ):
        raise DeskError(f"Mã ca không hợp lệ: {case_id}.")
    return int(digits)


def _case(row: sqlite3.Row) -> Case:
    return Case(
        case_id=f"H{row['id']}",
        customer_id=row["customer_id"],
        thread_id=row["thread_id"],
        run_id=row["run_id"],
        status=row["status"],
        reason=row["reason"],
        summary=row["summary"],
        opened_at=row["opened_at"],
        details=json.loads(row["details"]),
        assigned_to=row["assigned_to"],
    )
