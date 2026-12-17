"""The line between the harness and an LLM. A new vendor needs one new adapter and nothing else."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from gomay.harness.abort import AbortSignal
from gomay.harness.types import Message, ModelReply


class ModelError(Exception):
    """A classified failure. `kind` decides how to recover, see `errors.py`."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class ModelInfo:
    """Limits and prices. Prices are USD per million tokens."""

    name: str
    context_window: int = 64_000
    max_output_tokens: int = 4_000
    input_price: float = 0.0
    output_price: float = 0.0
    cached_price: float | None = None


@dataclass(frozen=True)
class ModelEvent:
    """Something inside one call: `text` (new characters), `retry` (drop the text so far) or `fallback`."""

    kind: str
    data: dict[str, Any]


Listener = Callable[[ModelEvent], None]


class ModelClient(Protocol):
    info: ModelInfo

    def complete(
        self,
        system: str,
        messages: Sequence[Message],
        *,
        tools: Sequence[dict[str, Any]] = (),
        allow_tools: bool = True,
        response_schema: dict[str, Any] | None = None,
        deadline: float | None = None,
        signal: AbortSignal | None = None,
        listener: Listener | None = None,
    ) -> ModelReply:
        """One reply, retrying passing faults. Raises ModelError or Aborted.

        `allow_tools=False` keeps the tool list in the request, so the prefix cache still hits, but forbids
        calls.
        """
        ...
