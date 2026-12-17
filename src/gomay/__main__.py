import argparse
import hmac
import os
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta
from getpass import getpass
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv

from gomay.agent.approval import describe
from gomay.agent.context import Conversations
from gomay.agent.planner import DEMO_MESSAGE, model_call, offline_model
from gomay.agent.runtime import Runtime
from gomay.agent.sample_shop import PEOPLE, SampleShop
from gomay.contracts.agent import Session
from gomay.contracts.quality import Event
from gomay.contracts.shop import Approval
from gomay.knowledge import memory, support
from gomay.knowledge.retrieval import Policies
from gomay.quality import events
from gomay.quality.events import EventLog
from gomay.quality.verify import verify
from gomay.shop.gateway import Gateway

SAMPLE_TIME = datetime.fromisoformat("2026-12-17T09:00:00+07:00")


def build_demo(stock: str) -> tuple[Runtime, Gateway, EventLog]:
    log = EventLog()
    policies = Policies(Path("data/policies"))
    gateway = Gateway(Path("data/shop/demo.json"), policies.search_policy, log.emit)
    gateway.reset_fixture("X02", None if stock == "available" else stock)
    agent = Runtime(
        recall=memory.recall,
        dispatch=gateway.dispatch,
        verify=verify,
        events=log.events,
        read_only=True,
    )
    return agent, gateway, log


def demo(stock: str):
    agent, _, log = build_demo(stock)
    session = Session(run_id="demo", thread_id="T8", customer_id="C01", as_of=SAMPLE_TIME)
    turn = agent.run_turn(session, DEMO_MESSAGE)
    print("DEMO · Chỉ đọc · Không gọi LLM")
    print(DEMO_MESSAGE)
    print(" → ".join(e.details["name"] for e in log.events if e.event == "tool"))
    print(turn.model_dump_json(indent=2))


def show_step(event: Event) -> None:
    """Print only control flow. Customer text, tool arguments and model output stay private."""
    details = event.details
    if event.event == "model":
        label = f"model {details['attempt']} · {details['purpose']}"
    elif event.event == "decision":
        label = f"chọn · {details['action']}"
    elif event.event == "tool":
        label = f"tool · {details['name']} · {'ok' if details['ok'] else 'lỗi'}"
    elif event.event == "verify":
        label = f"verify · {details['decision']}"
    elif event.event == "turn_end":
        label = (
            f"{details['status']} · {details['model_calls']} model · {details['tool_calls']} tool"
        )
    elif event.event in {"checkpoint_pause", "loop_guard", "blocked", "decision_rejected"}:
        label = event.event
    else:
        return
    print(f"  → {label}", file=sys.stderr, flush=True)


def build_agent(
    directory: Path, db: sqlite3.Connection, *, offline: bool, steps: bool = False
) -> Runtime:
    history = Conversations(db)
    # Prefer B1/B3 and D1 providers when they are present in the checkout.
    store = (
        memory.MemoryStore(directory / "memory.db") if hasattr(memory, "MemoryStore") else history
    )
    log = (
        EventLog(directory / "runs", group_by_run=True)
        if hasattr(events, "load_run_events")
        else EventLog()
    )

    def emit(event: Event):
        log.emit(event)
        if steps:
            show_step(event)

    policies = Policies(Path("data/policies"))
    gateway = Gateway(directory / "demo.json", policies.search_policy, emit)
    shop = gateway if hasattr(gateway, "propose") else SampleShop(gateway, db)
    return Runtime(
        recall=store.recall,
        remember=store.remember,
        history=history,
        dispatch=shop.dispatch,
        shop=shop,
        checkpoints=db,
        verify=verify,
        emit=emit,
        events=log.events,
        support=support.next_support_step if hasattr(support, "SupportGuide") else None,
        model=offline_model if offline else model_call,
    )


def chat(agent: Runtime, args):
    print("Chế độ mẫu" if agent.model is offline_model else "Model " + os.environ["MODEL_ID"])
    while True:
        try:
            message = args.message if args.message is not None else input("Bạn > ")
        except (EOFError, KeyboardInterrupt):
            return
        if message.strip() in {"/quit", "/exit"}:
            return
        if not message.strip():
            if args.message is not None:
                return
            continue
        session = Session(
            run_id=uuid4().hex,
            thread_id=args.thread,
            customer_id=args.customer,
            as_of=SAMPLE_TIME,
        )
        turn = agent.run_turn(session, message)
        print(turn.model_dump_json(indent=2))
        if args.message:
            return


def staff(agent: Runtime, args):
    role = PEOPLE[args.actor]
    token = os.getenv(f"GOMAY_{role.upper()}_TOKEN")
    if not token or not hmac.compare_digest(
        token.encode(), getpass("Mật khẩu nhân viên > ").encode()
    ):
        raise ValueError("Chưa đặt mật khẩu hoặc xác thực nhân viên thất bại.")
    queue = agent.approvals
    if args.action == "list":
        for key in queue.pending():
            proposal = queue.proposal(key)
            if proposal:
                print(key, describe(proposal))
        return
    if not args.request_id:
        raise ValueError("Cần mã yêu cầu.")
    proposal = queue.proposal(args.request_id)
    if not proposal:
        raise ValueError("Không tìm thấy phiếu.")
    if args.action == "resume":
        approval = queue.shop.decision(args.request_id)
        if not approval or approval.actor_id != args.actor:
            raise ValueError("Cần đúng nhân viên đã gửi quyết định.")
    else:
        approval = Approval(
            request_id=proposal.request_id,
            thread_id=proposal.session.thread_id,
            actor_id=args.actor,
            role=role,
            decision=args.action,
            at=proposal.session.as_of + timedelta(minutes=1),
        )
    print(agent.resume(proposal.session, approval).model_dump_json(indent=2))


def main() -> None:
    load_dotenv(".env", interpolate=False)
    parser = argparse.ArgumentParser(description="Gõ Mây · trợ lý cửa hàng giả lập")
    commands = parser.add_subparsers(dest="command", required=True)
    sample = commands.add_parser("demo", help="Chạy tình huống X02 với dữ liệu giả.")
    sample.add_argument("--stock", choices=["available", "empty", "timeout"], default="available")
    seed = commands.add_parser("seed", help="Chuẩn bị dữ liệu cửa hàng mẫu.")
    seed.add_argument("--profile", choices=["demo"], default="demo")
    customer = commands.add_parser("chat", help="Hội thoại với cửa hàng, /quit để thoát.")
    customer.add_argument("--customer", required=True)
    customer.add_argument("--thread", default="T1")
    customer.add_argument("--message")
    customer.add_argument("--offline", action="store_true")
    customer.add_argument("--steps", action="store_true", help="Hiện các bước xử lý trên stderr.")
    operator = commands.add_parser("staff", help="Xem và duyệt yêu cầu của cửa hàng mẫu.")
    operator.add_argument(
        "action",
        choices=["list", "approve", "reject", "revise", "resume"],
        default="list",
        nargs="?",
    )
    operator.add_argument("request_id", nargs="?")
    operator.add_argument("--actor", choices=PEOPLE, required=True)
    args = parser.parse_args()
    if args.command == "demo":
        demo(args.stock)
        return
    directory = Path(os.getenv("GOMAY_STATE_DIR", ".local/gomay"))
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    fixture = directory / "demo.json"
    if args.command == "seed":
        fixture.write_bytes(Path("data/shop/demo.json").read_bytes())
        print("Đã nạp dữ liệu cửa hàng mẫu.")
        return
    if not fixture.exists():
        parser.error("Chạy python -m gomay seed --profile demo trước.")
    with closing(sqlite3.connect(directory / "sessions.db", check_same_thread=False)) as db:
        if args.command == "staff":
            try:
                staff(build_agent(directory, db, offline=True), args)
            except ValueError as error:
                parser.error(str(error))
        else:
            agent = build_agent(
                directory, db, offline=args.offline or not os.getenv("MODEL_ID"), steps=args.steps
            )
            chat(agent, args)


if __name__ == "__main__":
    main()
