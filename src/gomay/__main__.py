import argparse
import sys
from pathlib import Path

from gomay.agent.demo import Demo
from gomay.agent.planner import DEMO_MESSAGE
from gomay.contracts.agent import Session
from gomay.knowledge.memory import recall
from gomay.knowledge.retrieval import Policies
from gomay.quality.events import EventLog
from gomay.quality.verify import verify
from gomay.shop.gateway import Gateway


def build_demo(stock: str) -> tuple[Demo, Gateway, EventLog]:
    log = EventLog()
    policies = Policies(Path("data/policies"))
    gateway = Gateway(Path("data/shop/demo.json"), policies.search_policy, log.emit)
    gateway.reset_fixture("X02", None if stock == "available" else stock)
    agent = Demo(recall=recall, dispatch=gateway.dispatch, verify=verify, events=log.events)
    return agent, gateway, log


def main() -> None:
    if sys.argv[1:2] != ["demo"]:
        from gomay.helpdesk.cli import main as helpdesk

        raise SystemExit(helpdesk())
    parser = argparse.ArgumentParser(description="Gõ Mây · demo chỉ đọc")
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="Chạy tình huống X02 với dữ liệu giả.")
    demo.add_argument("--stock", choices=["available", "empty", "timeout"], default="available")
    args = parser.parse_args()
    agent, _, log = build_demo(args.stock)
    session = Session(
        run_id="demo", thread_id="T8", customer_id="C01", as_of="2026-12-17T09:00:00+07:00"
    )
    turn = agent.run_turn(session, DEMO_MESSAGE)
    print("DEMO · Chỉ đọc · Không gọi LLM")
    print(DEMO_MESSAGE)
    print(" → ".join(e.details["name"] for e in log.events if e.event == "tool"))
    print(turn.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
