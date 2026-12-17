"""Run a bounded helper agent with its own conversation, after DeepSeek Harness `packages/subagent`.

The child sees only the task text and the tools it is given. It cannot ask for approval, so it can never
write. Its spend is charged to the parent turn and its log sits beside the parent's.
"""

from collections.abc import Sequence
from dataclasses import asdict, dataclass

from gomay.models.base import ModelClient

from .guards import Budget, LoopGuard
from .loop import AgentLoop, RunResult
from .permission import Access, Permissions, Rule
from .plugin import Plugin, RunState, StopReason
from .session import Session
from .tools import ToolRegistry


@dataclass(frozen=True)
class SubagentSpec:
    name: str
    system: str
    tools: ToolRegistry
    max_steps: int = 4
    plugins: Sequence[Plugin] = ()


def run_subagent(
    spec: SubagentSpec, task: str, parent: RunState, *, model: ModelClient | None = None
) -> RunResult:
    if any(tool.writes for tool in spec.tools):
        raise ValueError("A subagent may not hold write tools.")
    number = 1 + sum(e.data["name"] == spec.name for e in parent.session.of_type("plugin.subagent"))
    thread = f"{parent.session.thread_id}.{spec.name}-{parent.session.turn}-{number}"
    path = parent.session.path.with_name(f"{thread}.jsonl") if parent.session.path else None
    session = Session(thread, path=path)
    seconds = (
        None
        if parent.deadline is None
        else max(1.0, parent.deadline - parent.started - parent.elapsed)
    )
    loop = AgentLoop(
        model or parent.model,
        spec.tools,
        spec.system,
        plugins=[LoopGuard(), Budget(max_steps=spec.max_steps, max_seconds=seconds), *spec.plugins],
        permissions=Permissions([Rule("load_skill", Access.ALLOW)]),
    )
    result = loop.run(session, task, signal=parent.signal, host=parent.host)
    parent.session.append(
        "plugin.subagent",
        name=spec.name,
        thread_id=thread,
        reason=result.stop.reason.value,
        steps=result.steps,
        ok=result.stop.reason is StopReason.COMPLETED,
        usage=asdict(result.usage),
    )
    return result
