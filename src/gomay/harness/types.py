"""Plain data shared by model adapters and the loop. Nothing here depends on an LLM vendor."""

from dataclasses import astuple, dataclass, field
from typing import Any, Literal


@dataclass(frozen=True)
class ToolCall:
    """A call the model proposes. `arguments` stays raw JSON text: the harness parses and checks it."""

    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class Message:
    """One entry of the history. `context` holds facts the harness attaches for the model, kept apart from
    `content` so the log can always tell what the customer said from what the harness added."""

    role: Literal["user", "assistant", "tool"]
    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None
    context: dict[str, Any] | None = None

    @property
    def from_customer(self) -> bool:
        return self.role == "user" and self.context is not None


@dataclass(frozen=True)
class Usage:
    requests: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(*(a + b for a, b in zip(astuple(self), astuple(other), strict=True)))

    def __sub__(self, other: "Usage") -> "Usage":
        return Usage(*(a - b for a, b in zip(astuple(self), astuple(other), strict=True)))


@dataclass(frozen=True)
class ModelReply:
    """Either `tool_calls`, or `text` as the final answer."""

    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: str = "stop"
    usage: Usage = field(default_factory=Usage)
    model: str = ""
