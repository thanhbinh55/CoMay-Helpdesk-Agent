"""Build a ready agent from local files. The only place that knows which parts are used."""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from gomay.contracts.agent import Session
from gomay.harness.session import Observer, SessionStore
from gomay.knowledge.memory import MemoryStore
from gomay.knowledge.rerank import model_reranker, rerank
from gomay.knowledge.retrieval import Policies, Variant
from gomay.models.base import ModelClient
from gomay.models.structured import ModelCall

from .agent import ROOT, HelpdeskAgent, Settings
from .desk import StaffDesk
from .events import EventSink
from .graph import HelpdeskGraph, open_checkpoints
from .shop.mcp_client import McpShop
from .shop.service import ShopService
from .shop.store import ShopStore

HOME = ROOT / ".local/helpdesk"
LOCAL_TIME = timezone(timedelta(hours=7))


@dataclass
class App:
    agent: HelpdeskAgent
    graph: HelpdeskGraph
    shop: ShopService | McpShop
    home: Path

    def session(self, customer: str, thread: str, as_of: datetime | None = None) -> Session:
        return Session(
            run_id=f"run-{uuid.uuid4().hex[:8]}",
            thread_id=thread,
            customer_id=customer,
            as_of=as_of or datetime.now(LOCAL_TIME).replace(microsecond=0),
        )

    def close(self) -> None:
        if isinstance(self.shop, McpShop):
            self.shop.close()


def build_app(
    model: ModelClient,
    *,
    home: Path = HOME,
    runs: Path | None = None,
    variant: Variant = "rerank",
    use_mcp: bool = False,
    model_rerank: bool = False,
    settings: Settings = Settings(),
    observers: Iterable[Observer] = (),
) -> App:
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    events = EventSink(runs or home / "runs")
    reranker = model_reranker(ModelCall(model)) if model_rerank else rerank
    policies = Policies(variant=variant, reranker=reranker)
    path = home / "shop.db"
    if use_mcp:
        shop = McpShop(path, policies.search_policy, events.emit)
    else:
        shop = ShopService(ShopStore(path), policies.search_policy, events.emit)
    agent = HelpdeskAgent(
        model,
        shop=shop,
        policies=policies,
        memory=MemoryStore(home / "memory.db"),
        threads=SessionStore(home / "threads"),
        desk=StaffDesk(home / "desk.db"),
        events=events,
        settings=settings,
        observers=observers,
    )
    graph = HelpdeskGraph(agent, open_checkpoints(home / "graph.db"))
    return App(agent, graph, shop, home)
