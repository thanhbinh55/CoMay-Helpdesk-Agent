"""Command line for customers, staff and developers: `uv run python -m gomay.helpdesk --help`."""

import argparse
import hmac
import logging
import os
import sys
import threading
import uuid
from datetime import datetime
from getpass import getpass
from pathlib import Path

from gomay.contracts.agent import Session
from gomay.contracts.shop import Approval
from gomay.harness.abort import AbortSignal
from gomay.harness.session import LogEvent, SessionError
from gomay.knowledge.answer import answer
from gomay.knowledge.compare import compare, load_rag, render
from gomay.knowledge.memory import describe
from gomay.knowledge.retrieval import Policies
from gomay.models.base import ModelError
from gomay.models.config import ConfigError, load_env, model_from_env
from gomay.models.structured import ModelCall

from .agent import Settings
from .app import HOME, LOCAL_TIME, App, build_app
from .brief import write_brief
from .desk import DeskError
from .offline import OfflineModel
from .shop.business import Refused, staff_directory

DIM, BOLD, RESET = ("\033[2m", "\033[1m", "\033[0m") if sys.stdout.isatty() else ("", "", "")
HELP = """/memory  xem điều shop đã nhớ     /forget KHÓA  xóa một sở thích
/forget-all  ngừng dùng toàn bộ sở thích đã lưu\n/recall CÂU HỎI  xem sở thích liên quan mà không gửi tin\n/source MÃ  tra văn bản hiện hành của nguồn đã trích
/history  xem lại câu trả lời và kết quả duyệt
/usage   số lượt, token và chi phí của phiên
/case    trạng thái hỗ trợ
/requests  phiếu chờ duyệt trong hội thoại
/undo    bỏ lượt vừa rồi           /trace   xem từng bước của hội thoại
/compact  rút gọn ngữ cảnh phiên dài\n/help    xem lệnh                  /quit    thoát
Nhắn thêm trong lúc trợ lý đang trả lời thì trợ lý đọc luôn. Ctrl-C dừng câu đang trả lời."""


REFUSED = {
    "FORBIDDEN": "Không được phép: đổi và hoàn hàng cần quản lý duyệt, và quyết định phải khớp yêu cầu gốc.",
    "STALE_APPROVAL": "Yêu cầu này đã có quyết định, đã hủy hoặc không còn hiệu lực.",
}


def narrate(event: LogEvent) -> str | None:
    """One short line per step, for people who want to watch the agent work."""
    data = event.data
    match event.type:
        case "step.started":
            return f"bước {event.step} · chọn hành động"
        case "assistant.message" if data.get("finish_reason") != "harness":
            return "model · gọi công cụ" if data.get("tool_calls") else "model · soạn nháp"
        case "plugin.review":
            return "reviewer · đã kiểm" if data.get("ok") else "reviewer · bỏ qua"
        case "plugin.triage":
            steps = ", ".join(
                s["op"] if s["when"] == "always" else f"{s['op']} nếu {s['when']}"
                for s in data["triage"]["steps"]
            )
            return f"hiểu yêu cầu: {data['triage']['intent']} → {steps}"
        case "plugin.memory" if data["stored"] or data["recalled"]:
            return f"bộ nhớ: lưu {len(data['stored'])}, nhớ lại {len(data['recalled'])}"
        case "plugin.skill":
            return f"nạp kỹ năng: {data['name']}"
        case "tool.result":
            payload = data["payload"]
            refs = [p["chunk_id"] for p in payload.get("passages", [])]
            outcome = "đạt" if payload["ok"] else f"lỗi {payload['error']}"
            if payload.get("status") == "waiting_approval":
                outcome = "đề xuất, chưa ghi"
            extra = f" {', '.join(refs)}" if refs else ""
            return f"{data['name']} → {outcome}{extra} · {data['duration_ms']} ms"
        case "approval.asked":
            return f"chờ duyệt {data['request']['request_id']}"
        case "approval.decided":
            return f"quyết định {data['request_id']}: {data['outcome']} bởi {data['actor']}"
        case "plugin.verdict":
            rules = ", ".join(f["rule"] for f in data["failures"])
            return f"kiểm câu trả lời: {data['decision']}{f' ({rules})' if rules else ''}"
        case "model.retry" | "model.fallback":
            return f"{event.type}: {data.get('reason')}"
        case "history.compacted":
            return f"nén hội thoại: {data['tokens_before']} → {data['tokens_after']} token"
        case "turn.completed":
            spent = data.get("spent") or {}
            return (
                f"xong: {data['reason']} · {spent.get('requests', 0)} lời gọi model · "
                f"{data.get('tool_calls', 0)} công cụ · ${spent.get('cost_usd', 0):.4f} · {data.get('elapsed_ms', 0)} ms"
            )
    return None


def show_step(event: LogEvent) -> None:
    if line := narrate(event):
        print(f"{DIM}  · {line}{RESET}", file=sys.stderr, flush=True)


def _time(text: str) -> datetime:
    value = datetime.fromisoformat(text)
    return value if value.tzinfo else value.replace(tzinfo=LOCAL_TIME)


def _app(args, *, watch: bool = False) -> App:
    return build_app(
        OfflineModel() if args.offline else model_from_env(),
        home=args.home,
        settings=Settings(review=not args.offline),
        variant=args.variant,
        use_mcp=args.mcp,
        observers=[show_step] if watch else [],
    )


# --- customers ---


def ask(args) -> int:
    app = _app(args, watch=args.steps)
    try:
        session = app.session(args.customer, args.thread or f"T{uuid.uuid4().hex[:6]}", args.as_of)
        turn = app.graph.run_turn(session, args.message)
        if args.command == "chat":
            print(turn.model_dump_json(indent=2))
        else:
            print(f"{turn.message}\n{DIM}[{turn.status}]{RESET}")
    finally:
        app.close()
    return 0


def chat(args) -> int:
    if args.message is not None:
        return ask(args)
    app = _app(args, watch=args.steps)
    thread = args.thread or f"T{datetime.now():%m%d%H%M%S}"
    print(f"{BOLD}Gõ Mây{RESET} · khách {args.customer} · hội thoại {thread} · /help để xem lệnh")
    worker: threading.Thread | None = None
    signal = AbortSignal()

    def session() -> Session:
        return app.session(args.customer, thread, args.as_of)

    def respond(text: str) -> None:
        try:
            turn = app.graph.run_turn(session(), text, signal=signal)
            print(f"\n{BOLD}Shop:{RESET} {turn.message}\n{DIM}[{turn.status}]{RESET}")
        except ConnectionError:
            print("Mất kết nối cửa hàng. Kiểm tra phiếu trước khi thử lại.", file=sys.stderr)

        except (SessionError, ValueError) as error:
            print(f"\n{error}")
        print("Bạn: ", end="", flush=True)

    try:
        while True:
            for staff, text in app.agent.desk.unread(session()):
                print(f"{BOLD}Nhân viên {staff}:{RESET} {text}")
            try:
                text = input("Bạn: ").strip()
            except KeyboardInterrupt:
                if worker and worker.is_alive():
                    signal.abort()
                    worker.join()
                    continue
                break
            except EOFError:
                if worker:
                    worker.join()
                break
            if not text:
                continue
            if worker and worker.is_alive():
                if not text.startswith("/") and app.agent.steer(session(), text):
                    continue
                worker.join()
            if text.startswith("/"):
                if text in ("/quit", "/exit"):
                    break
                try:
                    _command(app, session(), text)
                except (SessionError, ValueError, ModelError) as exc:
                    print(str(exc), file=sys.stderr)
                except ConnectionError:
                    print("Mất kết nối cửa hàng. Hãy thử lại sau.", file=sys.stderr)
                continue
            signal = AbortSignal()
            worker = threading.Thread(target=respond, args=(text,), daemon=True)
            worker.start()
    finally:
        app.close()
    print()
    return 0


def _command(app: App, session: Session, text: str) -> None:
    name, _, value = text.partition(" ")
    if name == "/memory":
        facts = app.agent.memory.current(session)
        print("\n".join(f"{f.key} · {describe(f)}" for f in facts) or "Shop chưa nhớ gì về bạn.")
    elif name == "/requests":
        from .agent import thread_key

        waiting = [p for p in app.agent.pending() if thread_key(p.session) == thread_key(session)]
        for p in waiting:
            kind = getattr(p.write.args, "action", "ticket")
            label = {"exchange": "Đổi hàng", "refund": "Hoàn tiền", "ticket": "Phiếu hỗ trợ"}[kind]
            print(
                f"{p.request_id} · {label} · {p.write.args.order_id or 'chưa gắn đơn'} · chờ duyệt"
            )
        if not waiting:
            print("Không có phiếu chờ duyệt trong hội thoại này.")

    elif name == "/case":
        case = app.agent.desk.current(session)
        if not case:
            print("Chưa có ca cần hỗ trợ trong hội thoại này.")
        else:
            status = (
                "Đang chờ nhân viên"
                if not case.assigned_to
                else f"Nhân viên {case.assigned_to} đang hỗ trợ"
            )
            print(f"{case.case_id} · {status}")

    elif name == "/usage":
        thread = app.agent.open_thread(session)
        usage = thread.usage
        print(
            f"{thread.turn} lượt · {usage.requests} lần gọi model · {usage.total_tokens} token · {usage.cost_usd:.6f} USD"
        )

    elif name == "/history":
        for event in app.agent.open_thread(session).events:
            if event.type == "turn.completed":
                print(f"{event.turn} · {event.data['answer']}")

    elif name == "/source":
        ref = value.strip().strip("[]")
        thread = app.agent.open_thread(session)
        cited = any(f"[{ref}]" in e.data["answer"] for e in thread.of_type("turn.completed"))
        if not cited or ref not in app.agent.policies.by_id:
            print("Không có trích dẫn còn hiệu lực trong hội thoại.")
        else:
            chunk = app.agent.policies.open(ref)
            print(f"[{ref}] {chunk.passage.content} · {chunk.source} · {chunk.passage.version}")

    elif name == "/forget-all":
        if value.strip() != "CONFIRM":
            print("Gõ /forget-all CONFIRM để ngừng dùng mọi sở thích. Lịch sử vẫn được giữ.")
        else:
            count = app.agent.memory.forget_all(session)
            print(f"Đã ngừng dùng {count} sở thích.")

    elif name == "/recall":
        facts = app.agent.memory.recall(session, value.strip())
        print("\n".join(describe(f) for f in facts) or "Không có sở thích liên quan.")

    elif name == "/forget":
        print("Đã xóa." if app.agent.memory.forget(session, value.strip()) else "Không có mục này.")
    elif name == "/undo":
        from gomay.harness.loop import pending_approvals

        thread = app.agent.open_thread(session)
        if pending_approvals(thread):
            print("Còn phiếu đang chờ duyệt. Hãy xử lý phiếu trước khi bỏ lượt.")
            return
        if (
            thread.of_type("approval.decided")
            and thread.of_type("approval.decided")[-1].turn == thread.turn
        ):
            print("Không thể dùng /undo để đảo ngược quyết định đã ghi.")
            return

        question = app.agent.undo(session)
        print(f"Đã bỏ câu: {question}" if question else "Chưa có gì để bỏ.")
    elif name == "/compact":
        changed = app.agent.compact(session)
        print("Đã rút gọn ngữ cảnh." if changed else "Chưa cần rút gọn ngữ cảnh.")
    elif name == "/trace":
        _print_trace(app.agent.open_thread(session).events)
    else:
        print(HELP)


# --- staff ---


def _person(code: str) -> dict:
    people = staff_directory()
    if code not in people:
        raise DeskError(f"Không có nhân viên {code}.")
    return people[code]


def staff(args) -> int:
    """Roles come from the staff list. A flag cannot turn staff into a manager."""
    person = _person(args.actor)
    load_env()
    # Role tokens from the original A CLI belong to S01 and M01 only.
    name = {"M01": "MANAGER", "S01": "STAFF"}.get(args.actor, args.actor)
    token = os.getenv(f"GOMAY_{name}_TOKEN")
    if not token:
        raise DeskError(f"Chưa đặt GOMAY_{name}_TOKEN cho nhân viên {args.actor}.")
    try:
        supplied = getpass("Mật khẩu nhân viên > ")
    except (EOFError, KeyboardInterrupt):
        raise DeskError("Đã dừng xác thực nhân viên.") from None
    if not hmac.compare_digest(token.encode(), supplied.encode()):
        raise DeskError("Xác thực nhân viên thất bại.")
    # Only the response and summary paths can call a model.
    if args.action not in {"approve", "reject", "revise", "resume", "brief"}:
        args.offline = True

    app = _app(args, watch=args.steps)
    desk = app.agent.desk
    try:
        if args.action == "inspect":
            proposal = app.shop.proposal(args.target) if args.target else None
            if not proposal:
                raise DeskError("Không tìm thấy phiếu.")
            decision = app.shop.decision(proposal.request_id)
            print(
                f"{proposal.request_id} · {proposal.session.customer_id}/{proposal.session.thread_id} · {proposal.write.name}"
            )
            print(proposal.write.args.model_dump(exclude_none=True))
            print("Nguồn ·", ", ".join(proposal.policy_refs) or "không áp dụng")
            print(
                f"Quyết định · {decision.decision} · {decision.actor_id}"
                if decision
                else "Chưa có quyết định."
            )
            return 0

        if args.action == "list":
            interrupted = app.graph.interrupted()
            for p in app.agent.pending():
                if p.request_id in interrupted:
                    continue
                call = p.write.args.model_dump(exclude_none=True)
                print(
                    f"{p.request_id} · {p.session.customer_id}/{p.session.thread_id} · {p.write.name} {call}"
                )
                print(
                    f"     căn cứ {', '.join(p.policy_refs) or 'không áp dụng'} · đơn v{p.order_version}"
                )
            for p, decision in interrupted.values():
                print(
                    f"{p.request_id} · xử lý bị ngắt. Chạy `staff resume {p.request_id} --actor {decision.actor_id}`."
                )
            for c in desk.cases():
                owner = f" · {c.assigned_to}" if c.assigned_to else ""
                print(
                    f"{c.case_id} · {c.customer_id}/{c.thread_id} · {c.status}{owner} · {c.reason}\n     {c.summary}"
                )
            return 0
        if args.action == "mine":
            owned = [c for c in desk.cases() if c.assigned_to == args.actor]
            for c in owned:
                print(f"{c.case_id} · {c.customer_id}/{c.thread_id} · {c.reason} · {c.summary}")
            if not owned:
                print("Bạn chưa nhận ca nào.")
            return 0

        if args.action == "workload":
            stats = desk.workload()
            print(f"Chờ nhận · {stats['waiting']}")
            for staff_id, count in stats["active"].items():
                print(f"{staff_id} · {count} ca đang xử lý")
            return 0

        if args.action == "next":
            case = desk.next_case(args.actor)
            print(
                f"{args.actor} nhận {case.case_id} · {case.summary}" if case else "Không có ca chờ."
            )
            return 0

        if not args.target:
            raise DeskError("Thiếu mã yêu cầu hoặc mã ca.")
        if args.action in ("approve", "reject", "revise"):
            found = next((p for p in app.agent.pending() if p.request_id == args.target), None)
            if found is None:
                raise DeskError(f"Không có yêu cầu {args.target} đang chờ.")
            approval = Approval(
                request_id=found.request_id,
                thread_id=found.session.thread_id,
                actor_id=args.actor,
                role=person["role"],
                decision=args.action,
                at=max(args.as_of or datetime.now(LOCAL_TIME), found.session.as_of),
            )
            turn = app.graph.resume(found.session, approval)
            print(f"[{turn.status}] Gửi khách: {turn.message}")
        elif args.action == "resume":
            interrupted = app.graph.interrupted().get(args.target)
            if interrupted is None:
                raise DeskError(f"Yêu cầu {args.target} không bị ngắt giữa chừng.")
            found, decision = interrupted
            if decision.actor_id != args.actor or decision.role != person["role"]:
                raise DeskError("Cần đúng nhân viên đã gửi quyết định.")
            turn = app.graph.resume(found.session, decision)
            print(f"[{turn.status}] Gửi khách: {turn.message}")
        elif args.action == "claim":
            print(f"{args.actor} nhận ca {desk.claim(args.target, args.actor).case_id}.")
        elif args.action == "note":
            desk.add_note(args.target, args.actor, " ".join(args.text))
            print("Đã lưu ghi chú nội bộ.")
        elif args.action == "replies":
            for r in desk.reply_history(args.target, args.actor):
                status = "đã đọc" if r["seen"] else "chưa đọc"
                print(f"{r['staff']} · {status} · {r['text']}")

        elif args.action == "notes":
            for row in desk.notes(args.target, args.actor):
                print(f"{row['created_at']} UTC · {row['staff']} · {row['body']}")

        elif args.action == "conversation":
            case = next(
                (
                    c
                    for c in desk.cases()
                    if c.case_id == args.target and c.assigned_to == args.actor
                ),
                None,
            )
            if not case:
                raise DeskError("Chỉ nhân viên phụ trách mới được đọc hội thoại của ca.")
            thread = app.agent.open_thread(
                app.session(case.customer_id, case.thread_id, args.as_of)
            )
            for e in thread.events:
                if e.type == "user.message":
                    print("Khách ·", e.data["content"])
                elif e.type == "turn.completed":
                    print("Shop ·", e.data["answer"])

        elif args.action == "transfer":
            if len(args.text) != 1:
                raise DeskError("Cần một mã nhân viên nhận ca.")
            recipient = args.text[0]
            _person(recipient)
            case = desk.transfer(args.target, args.actor, recipient)
            print(f"Đã chuyển {case.case_id} cho {case.assigned_to}.")

        elif args.action == "release":
            case = desk.release(args.target, args.actor)
            print(f"Đã trả ca {case.case_id} về hàng chờ.")

        elif args.action == "reply":
            desk.reply(args.target, args.actor, " ".join(args.text))
            print("Đã gửi.")
        elif args.action == "reconcile":
            print("Đã đối soát biên nhận", desk.reconcile(args.target, args.actor, app.shop))

        elif args.action == "resolve":
            desk.resolve(args.target, args.actor)
            print("Đã đóng ca. Trợ lý tự động trả lời lại hội thoại này.")
        elif args.action == "brief":
            case = next((c for c in desk.cases() if c.case_id == args.target), None)
            if case is None:
                raise DeskError(f"Không có ca {args.target}.")
            print(
                write_brief(
                    app.agent, case, app.session(case.customer_id, case.thread_id, args.as_of)
                )
            )
    finally:
        app.close()
    return 0


# --- developers ---


def inbox(args) -> int:
    """Read staff messages for a single customer and thread without a model."""
    from .desk import StaffDesk

    session = Session(
        run_id="inbox",
        thread_id=args.thread,
        customer_id=args.customer,
        as_of=args.as_of or datetime.now(LOCAL_TIME),
    )
    desk = StaffDesk(args.home / "desk.db")
    messages = desk.unread(session, mark_seen=args.mark_read)
    for staff, text in messages:
        print(f"{staff} · {text}")
    if not messages:
        print("Không có tin nhắn mới.")
    return 0


def sessions(args) -> int:
    from gomay.harness.session import SessionStore

    threads = SessionStore(args.home / "threads").list()
    if args.customer:
        from .agent import thread_key

        prefix = (
            thread_key(
                Session(
                    customer_id=args.customer,
                    thread_id="filter",
                    run_id="list",
                    as_of=datetime.now(LOCAL_TIME),
                )
            ).split(".")[0]
            + "."
        )
        threads = [s for s in threads if s.thread_id.startswith(prefix)]
    if args.usage:
        print(
            f"{len(threads)} hội thoại · {sum(s.turns for s in threads)} lượt · {sum(s.usage.total_tokens for s in threads)} token · {sum(s.usage.cost_usd for s in threads):.6f} USD"
        )
        return 0
    for s in threads:
        print(f"{s.thread_id:24} {s.turns:3} lượt  ${s.usage.cost_usd:.4f}  {s.title}")
    return 0


def trace(args) -> int:
    from gomay.harness.session import SessionStore

    events = SessionStore(args.home / "threads").load(args.thread_file).events
    if args.turn is not None:
        events = [event for event in events if event.turn == args.turn]
        if not events or args.turn < 1:
            raise ValueError("Không tìm thấy lượt chat.")
    if args.steps_only:
        for event in events:
            show_step(event)
    else:
        _print_trace(events)
    return 0


def _print_trace(events: list[LogEvent]) -> None:
    for event in events:
        if event.type == "user.message":
            print(f"\n{BOLD}Khách:{RESET} {event.data['content']}")
        elif event.type == "turn.completed":
            print(f"{BOLD}Shop:{RESET} {event.data['answer']}")
        show_step(event)


def search(args) -> int:
    policies = Policies(variant=args.variant)
    draft, found = answer(policies.search_policy, args.query, args.sku)
    print(f"{draft.message}\n")
    for passage in found.passages:
        chunk = policies.open(passage.chunk_id)
        print(
            f"[{passage.chunk_id}] {passage.content}\n{DIM}    data/policies/{chunk.source}{RESET}"
        )
    return 0


def compare_runs(args) -> int:
    print(render(compare(load_rag(args.base), load_rag(args.rerank))))
    return 0


def expand(args) -> int:
    from gomay.knowledge.expand import build_questions, save_questions
    from gomay.knowledge.retrieval import POLICY_DIR

    built = build_questions(Policies(embedders=[]).index, ModelCall(model_from_env()))
    path = save_questions(POLICY_DIR, built)
    print(f"{sum(len(e['questions']) for e in built.values())} cách hỏi → {path}")
    return 0


def evaluate(args) -> int:
    from concurrent.futures import ThreadPoolExecutor

    from .evaluate import load_cases, run_case

    if args.trials < 1 or not 1 <= args.jobs <= 4:
        raise ValueError("Cần ít nhất một lượt và từ 1 đến 4 ca chạy song song.")
    requested = {value.strip().upper() for group in args.case or [] for value in group.split(",")}
    suite = load_cases()
    unknown = requested - {c["id"] for c in suite}
    if unknown:
        raise ValueError(f"Mã ca không hợp lệ: {sorted(unknown)}")
    cases = [c for c in suite if not requested or c["id"] in requested]
    if args.plan:
        print(
            f"{len(cases)} ca · {len(cases) * args.trials} lượt · {args.variant} · {args.jobs} luồng"
        )
        for case in cases:
            print(
                f"{case['id']} · {case['category']} · {case['expected']['status']} · {case['expected']['writes']} lần ghi dự kiến"
            )
        return 0

    if args.out is not None:
        if args.out.exists() and (not args.out.is_dir() or any(args.out.iterdir())):
            raise ValueError("Thư mục kết quả đã có dữ liệu. Chọn thư mục mới để giữ riêng audit.")
    model = model_from_env()
    if args.out is not None:
        args.out.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            (args.out / ".running").touch(exist_ok=False)
        except FileExistsError as exc:
            raise ValueError("Thư mục kết quả đang được dùng.") from exc

    jobs = [(case, trial) for case in cases for trial in range(1, args.trials + 1)]

    def run(job):
        case, trial = job
        return run_case(
            case, model, variant=args.variant, use_mcp=args.mcp, runs=args.out, label=f"t{trial}"
        )

    with ThreadPoolExecutor(args.jobs) as pool:
        trials = list(pool.map(run, jobs))
    if args.out is not None and all(item.valid for item in trials):
        (args.out / ".running").unlink()

    steady = 0
    for case in cases:
        mine = [t for t in trials if t.case_id == case["id"]]
        good = sum(t.passed for t in mine)
        steady += good == len(mine)
        print(f"{case['id']}  {good}/{len(mine)}  {case['category']}")
        for problem in sorted({f for t in mine for f in t.failures}):
            print(f"      {problem}")
    cost = sum(t.cost_usd for t in trials)
    lost = sum(not t.valid for t in trials)
    if lost:
        print(f"{lost} lượt KHÔNG TÍNH ĐƯỢC vì model không phản hồi. Chạy lại trước khi báo số.")
    print(
        f"{sum(t.passed for t in trials)}/{len(trials)} lượt đạt · {steady}/{len(cases)} ca đạt mọi lượt · "
        f"{model.info.name} · {args.variant} · ${cost:.4f}"
    )
    return 0 if all(t.passed for t in trials) else 1


def seed(args) -> int:
    from .shop.store import ShopStore

    store = ShopStore(args.home / "shop.db")
    data = store.snapshot()
    print(
        f"Đã chuẩn bị {len(data['orders'])} đơn và {len(data['inventory'])} mã hàng trong {args.home}."
    )
    return 0


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="gomay", description="Trợ lý cửa hàng Gõ Mây")
    root.add_argument(
        "--home",
        type=Path,
        default=Path(os.getenv("GOMAY_STATE_DIR") or HOME),
        help="Thư mục dữ liệu chạy",
    )
    root.add_argument("--variant", choices=["base", "rerank"], default="rerank")
    root.add_argument("--mcp", action="store_true", help="Gọi cửa hàng qua MCP")
    root.add_argument("--as-of", type=_time, help="Giờ giả lập, ví dụ 2026-12-17T09:00")
    commands = root.add_subparsers(dest="command", required=True)

    def add(name: str, run, help: str) -> argparse.ArgumentParser:
        command = commands.add_parser(name, help=help)
        command.set_defaults(run=run)
        return command

    for name, run, text in (("chat", chat, "Trò chuyện nhiều lượt"), ("ask", ask, "Hỏi một câu")):
        command = add(name, run, text)
        command.add_argument("--customer", default="C01")
        command.add_argument("--thread", default="T1" if name == "chat" else None)
        command.add_argument("--offline", action="store_true", help="Dùng model mẫu cục bộ")
        if name == "chat":
            command.add_argument("--message", help="Trả một lượt dưới dạng JSON rồi thoát")
        command.add_argument("--steps", action="store_true", help="Hiện từng bước xử lý")
        if name == "ask":
            command.add_argument("message")
    command = add("staff", staff, "Duyệt yêu cầu và nhận ca")
    command.add_argument(
        "action",
        nargs="?",
        default="list",
        choices=[
            "list",
            "inspect",
            "approve",
            "reject",
            "revise",
            "resume",
            "mine",
            "workload",
            "next",
            "claim",
            "release",
            "conversation",
            "transfer",
            "note",
            "notes",
            "replies",
            "reply",
            "resolve",
            "reconcile",
            "brief",
        ],
    )
    command.add_argument("target", nargs="?", help="Mã yêu cầu R… hoặc mã ca H…")
    command.add_argument("text", nargs="*")
    command.add_argument(
        "--actor", required=True, help="Mã nhân viên trong data/helpdesk/staff.json"
    )
    command.add_argument("--steps", action="store_true")
    command.add_argument("--offline", action="store_true")
    command = add("inbox", inbox, "Xem tin nhắn nhân viên chưa đọc")
    command.add_argument("--customer", required=True)
    command.add_argument("--thread", default="T1")
    command.add_argument("--mark-read", action="store_true", help="Đánh dấu các tin đã xem")

    command = add("sessions", sessions, "Liệt kê hội thoại")
    command.add_argument("--customer", help="Chỉ lấy phiên của khách này")
    command.add_argument(
        "--usage", action="store_true", help="Tổng hợp chi phí, không hiện nội dung"
    )
    command = add("trace", trace, "Xem lại từng bước")
    command.add_argument("thread_file", help="Ví dụ C01.T1")
    command.add_argument("--turn", type=int, help="Xem riêng một lượt")
    command.add_argument("--steps-only", action="store_true", help="Chỉ hiện các bước xử lý")
    command = add("search", search, "Tìm trong tài liệu, không cần model")
    command.add_argument("query")
    command.add_argument("--sku")
    command = add("compare", compare_runs, "Đối chiếu truy xuất của hai bản đo")
    command.add_argument("base", type=Path)
    command.add_argument("rerank", type=Path)
    command = add("eval", evaluate, "Chạy 10 ca nghiệm thu bằng model thật")
    command.add_argument("--plan", action="store_true", help="Xem ca và số lượt trước khi gọi API")

    command.add_argument("--case", action="append")
    command.add_argument("--trials", type=int, default=3)
    command.add_argument("--jobs", type=int, default=3)
    command.add_argument("--out", type=Path, help="Lưu trace và audit vào thư mục này")
    add("seed", seed, "Khởi tạo cửa hàng giả lập").add_argument(
        "--profile", choices=["demo"], default="demo"
    )
    add("expand", expand, "Sinh lại các cách hỏi sau khi sửa tài liệu")
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    try:
        return args.run(args)
    except ConnectionError:
        print("Mất kết nối cửa hàng. Kiểm tra trạng thái trước khi thử lại.", file=sys.stderr)
        return 2

    except Refused as error:
        print(REFUSED.get(str(error), str(error)), file=sys.stderr)
        return 2
    except (ConfigError, DeskError, SessionError, ModelError, ValueError) as error:
        print(error, file=sys.stderr)
        return 2
