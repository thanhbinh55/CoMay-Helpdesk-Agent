import argparse
import os
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from gomay.agent.context import Conversations
from gomay.agent.planner import DEMO_MESSAGE, model_call, offline_model
from gomay.agent.runtime import Runtime
from gomay.contracts.agent import Session
from gomay.knowledge import memory, support
from gomay.knowledge.retrieval import Policies
from gomay.quality import events
from gomay.quality.events import EventLog
from gomay.quality.verify import verify
from gomay.shop.gateway import Gateway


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
    session = Session(
        run_id="demo", thread_id="T8", customer_id="C01", as_of="2026-12-17T09:00:00+07:00"
    )
    turn = agent.run_turn(session, DEMO_MESSAGE)
    print("DEMO · Chỉ đọc · Không gọi LLM")
    print(DEMO_MESSAGE)
    print(" → ".join(e.details["name"] for e in log.events if e.event == "tool"))
    print(turn.model_dump_json(indent=2))


def build_agent(directory: Path, db: sqlite3.Connection, *, offline: bool) -> Runtime:
    history = Conversations(db)
    # The main branch ships read-only fixtures. Pick up the B1/B3 and D1 providers when present.
    store = (
        memory.MemoryStore(directory / "memory.db") if hasattr(memory, "MemoryStore") else history
    )
    log = (
        EventLog(directory / "runs", group_by_run=True)
        if hasattr(events, "load_run_events")
        else EventLog()
    )
    policies = Policies(Path("data/policies"))
    gateway = Gateway(directory / "demo.json", policies.search_policy, log.emit)
    return Runtime(
        recall=store.recall,
        remember=store.remember,
        history=history,
        dispatch=gateway.dispatch,
        verify=verify,
        emit=log.emit,
        events=log.events,
        support=support.next_support_step if hasattr(support, "SupportGuide") else None,
        model=offline_model if offline else model_call,
    )


def chat(agent: Runtime, args):
    print("Chế độ mẫu" if agent.model is offline_model else "Model " + os.environ["MODEL_ID"])
    while True:
        try:
            message = args.message or input("Bạn > ")
        except (EOFError, KeyboardInterrupt):
            return
        if message.strip() in {"/quit", "/exit"}:
            return
        if not message.strip():
            if args.message:
                return
            continue
        session = Session(
            run_id=uuid4().hex,
            thread_id=args.thread,
            customer_id=args.customer,
            as_of=datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")),
        )
        turn = agent.run_turn(session, message)
        print(turn.model_dump_json(indent=2))
        if args.message:
            return


def main() -> None:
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
    with closing(sqlite3.connect(directory / "sessions.db")) as db:
        agent = build_agent(directory, db, offline=args.offline or not os.getenv("MODEL_ID"))
        chat(agent, args)


if __name__ == "__main__":
    main()
