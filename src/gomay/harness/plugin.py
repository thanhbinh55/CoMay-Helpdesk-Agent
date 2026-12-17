"""Hooks of the loop. Budgets, loop detection, compaction, triage and answer checks are all plugins.

From DeepSeek Harness ("everything is a plugin"), Claude Code hooks (UserPromptSubmit, PreToolUse,
PostToolUse, Stop) and Pi `prepareRequest`.
"""

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from gomay.models.base import ModelClient, ModelError

from .abort import AbortSignal
from .session import Session
from .tools import Tool, ToolResult
from .types import ToolCall, Usage


class StopReason(str, Enum):
    COMPLETED = "completed"
    NEED_INPUT = "need_input"  # The answer is a question to the customer.
    WAITING = "waiting_approval"  # Parked until a person decides.
    DENIED = "denied"
    BUDGET = "budget_exhausted"
    LOOP = "loop_detected"
    STUCK = "stuck"
    NEEDS_HUMAN = "needs_human"
    INTERRUPTED = "interrupted"


@dataclass(frozen=True)
class Stop:
    """`answer` is a usable reply from the model. None means the turn ended without one."""

    reason: StopReason
    code: str
    detail: str = ""
    answer: str | None = None


@dataclass(frozen=True)
class Retry:
    """The answer is not good enough. `feedback` goes back to the model and costs budget."""

    feedback: str


@dataclass(frozen=True)
class Amend:
    """Change what the model reads of a tool result. The log keeps the original."""

    note: str | None = None
    content: str | None = None


@dataclass(frozen=True)
class CallRecord:
    step: int
    call_id: str
    name: str
    signature: str  # Normalised arguments: same meaning, same string.
    result: ToolResult
    writes: bool = False


@dataclass
class RunState:
    """State of one turn. Plugins read it here and do not keep their own counts."""

    session: Session
    model: ModelClient
    system: str
    tool_schemas: list[dict[str, Any]]
    signal: AbortSignal = field(default_factory=AbortSignal)
    host: Any = None  # Trusted application state, handed to tools and never to the model.
    context: dict[str, Any] = field(default_factory=dict)  # Sent to the model with the message.
    started: float = field(default_factory=time.monotonic)
    deadline: float | None = None
    step: int = 0
    allow_tools: bool = True
    required_reads: list[ToolCall] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)
    calls: list[CallRecord] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._usage_before = self.session.usage

    @property
    def usage(self) -> Usage:
        """Everything this turn spent: triage, loop, compaction and subagents."""
        return self.session.usage - self._usage_before

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started


class Plugin:
    """Override what you need. Reset per-turn state in `on_run_start`."""

    def on_run_start(self, run: RunState) -> None:
        """Start of a turn, including a resumed one."""

    def on_message(self, run: RunState, text: str) -> Stop | None:
        """A customer message, before it enters history. Return a Stop to answer without the model."""

    def check_stop(self, run: RunState) -> Stop | None:
        """Before every model call, which means after every step."""

    def before_model(self, run: RunState) -> None:
        """Right before the request goes out. The place to shorten history."""

    def on_model_error(self, run: RunState, error: ModelError) -> bool:
        """Return True when the plugin fixed the cause and the call is worth repeating."""
        return False

    def before_tool(self, run: RunState, tool: Tool, signature: str) -> ToolResult | None:
        """Return a result to block the call and show that result instead."""

    def after_tool(self, run: RunState, record: CallRecord) -> Amend | None:
        """Runs for every call, blocked and malformed ones included."""

    def on_final(self, run: RunState, text: str) -> Stop | Retry | None:
        """The model answered: accept (None), send it back (Retry) or end differently (Stop)."""

    def on_finish(self, run: RunState, stop: Stop, answer: str) -> None:
        """The turn is over and logged."""
