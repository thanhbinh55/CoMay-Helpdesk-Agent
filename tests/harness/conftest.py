import pytest
from pydantic import BaseModel, ConfigDict, Field

from gomay.harness.guards import Budget, LoopGuard
from gomay.harness.loop import AgentLoop
from gomay.harness.permission import SideEffect
from gomay.harness.session import Session
from gomay.harness.tools import Plan, Tool, ToolError, ToolRegistry
from gomay.models.scripted import ScriptedModel


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item: str = Field(min_length=1)


class Ledger:
    """A toy business: look items up, and write one after approval."""

    def __init__(self):
        self.stock = {"a": 1, "b": 2}
        self.written: list[tuple[str, str]] = []
        self.plans = 0

    def look(self, args, context):
        """Look one item up."""
        if args.item not in self.stock:
            raise ToolError("not_found", "Thử mã khác.")
        return {"item": args.item, "count": self.stock[args.item]}

    def plan(self, args, context):
        if args.item not in self.stock:
            raise ToolError("not_found", "Không có mã này.")
        self.plans += 1
        return Plan(f"R{self.plans}", f"Ghi {args.item}", {"count": self.stock[args.item]})

    def write(self, args, context):
        self.written.append((context.request_id, args.item))
        return {"written": args.item}


@pytest.fixture
def ledger():
    return Ledger()


@pytest.fixture
def registry(ledger):
    return ToolRegistry(
        [
            Tool("look", "Tra một mã.", Item, ledger.look),
            Tool(
                "write",
                "Ghi một mã.",
                Item,
                ledger.write,
                plan=ledger.plan,
                side_effect=SideEffect.WRITE_FINAL,
            ),
        ]
    )


@pytest.fixture
def agent(registry):
    """Run one scripted turn. Returns the result, the model and the session."""

    def run(turns, *, plugins=None, session=None, text="hỏi", repeat_last=False, **options):
        model = ScriptedModel(turns, repeat_last=repeat_last)
        session = session or Session("t")
        guards = [LoopGuard(), Budget()] if plugins is None else plugins
        loop = AgentLoop(
            model, options.pop("tools", registry), "hệ thống", plugins=guards, **options
        )
        return loop.run(session, text), model, session

    return run
