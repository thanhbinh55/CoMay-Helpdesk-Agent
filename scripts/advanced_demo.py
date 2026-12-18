"""Reproduce F9 and F10 offline with real MCP/SQLite and deterministic model replies."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from gomay.contracts.agent import Session
from gomay.contracts.quality import Verdict
from gomay.helpdesk.app import build_app
from gomay.helpdesk.evaluate import AS_OF
from gomay.helpdesk.offline import OfflineModel
from gomay.models.scripted import ScriptedModel, call, say
from gomay.quality.events import load_run_events
from tests.helpdesk.scripts import POLICY, QUESTION, plan, search


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def demonstrate(out: Path) -> dict:
    out.mkdir(parents=True, mode=0o700, exist_ok=False)
    report = {}
    with TemporaryDirectory(prefix="gomay-extra-") as folder:
        root = Path(folder)
        session = Session(customer_id="C02", thread_id="T1", as_of=AS_OF, run_id="F9")
        app = build_app(OfflineModel(), home=root / "mcp", runs=out, use_mcp=True)
        try:
            turn = app.graph.run_turn(session, "Tra đơn GM1025")
            events = load_run_events(out / "F9")
            mcp = [
                e for e in events if e.event == "mcp" and e.details["name"] == "get_order_status"
            ]
            require(turn.status == "DONE" and len(mcp) == 1, "MCP không trả kết quả")
            mid = mcp[0].call_id
            require(
                mid
                and mid == mcp[0].details["server_call_id"]
                and any(e.event == "tool" and e.call_id == mid and e.details["ok"] for e in events),
                "Mã gọi MCP và audit không khớp",
            )
            report["F9"] = {
                "model": "offline",
                "transport": "MCP stdio",
                "call_id": mid,
                "result": turn.model_dump(),
            }
        finally:
            app.close()

        # A wrong number is caught by code. Separately force the reviewer to
        # reject two grounded drafts to exercise the handoff path deterministically.
        reject = say(Verdict(decision="revise", failures=[]).model_dump_json())
        wrong = say(POLICY.replace("7 ngày", "30 ngày"))
        for name, replies in [
            ("F10-check", [wrong, wrong]),
            ("F10-review", [say(POLICY), reject, say(POLICY), reject]),
        ]:
            session = session.model_copy(update={"run_id": name})
            model = ScriptedModel([plan("policy", "explain_policy"), call(search()), *replies])
            app = build_app(model, home=root / name, runs=out)
            try:
                turn = app.graph.run_turn(session, QUESTION)
                desk = app.agent.desk
                case = desk.current(session)
                require(
                    turn.status == "HUMAN_PENDING" and case and "30 ngày" not in turn.message,
                    "Thiếu bàn giao",
                )
                events = load_run_events(out / name)
                checks = [e.details["decision"] for e in events if e.event == "verifier_check"]
                reviews = [e.details["decision"] for e in events if e.event == "review"]
                require(checks == ["revise", "handoff"], "Thứ tự kiểm chứng sai")
                require(
                    reviews == (["revise", "revise"] if name == "F10-review" else []),
                    "Reviewer chạy sai thời điểm",
                )
                staff = "S01"
                claimed = desk.claim(case.case_id, staff)
                answer = "Mình đã nhận ca và sẽ kiểm tra chính sách cho bạn."
                desk.reply(case.case_id, staff, answer)
                received = desk.unread(session)
                require(received == [(staff, answer)], "Khách chưa nhận được trả lời")
                closed = desk.resolve(case.case_id, staff)
                report[name] = {
                    "model": "scripted",
                    "case": case.case_id,
                    "review": reviews,
                    "check": checks,
                    "status": [turn.status, claimed.status, closed.status],
                    "staff": staff,
                    "received": received,
                }
            finally:
                app.close()
    (out / "result.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="Thư mục mới để ghi bằng chứng")
    print(json.dumps(demonstrate(parser.parse_args().out), ensure_ascii=False, indent=2))
