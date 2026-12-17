"""Tool registry and execution pipeline: find, repair and check arguments, run, check the result.

- DeepSeek Harness `packages/core/tools`: staged pipeline, errors are data, typed results, bounded
  parallelism, exclusive tools run alone.
- Pi `agent-loop.ts`: every call gets a result, even when blocked, aborted or malformed.
- Hermes `conversation_loop.py`: repair slightly broken names and arguments, suggest the right name.
- OpenAI Agents SDK `function_schema.py`: JSON Schema from type hints.

Results follow one shape: {"ok": true, ...} or {"ok": false, "error": ..., "hint": ...}.
"""

import ast
import difflib
import inspect
import json
import logging
import queue
import re
import threading
import time
import typing
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from .abort import POLL_SECONDS, Aborted, AbortSignal
from .permission import SideEffect
from .text import truncate_middle
from .types import ToolCall

log = logging.getLogger(__name__)

MAX_PARALLEL = 8
TRANSIENT_ATTEMPTS = 2
DOWN = "Hệ thống tra cứu đang lỗi. Không gọi lại y hệt. Báo khách là hiện chưa tra được."


class ToolError(Exception):
    """A business error the model should read. `hint` names the next step."""

    def __init__(self, error: str, hint: str) -> None:
        super().__init__(error)
        self.error = error
        self.hint = hint


class TransientToolError(Exception):
    """A passing fault. Reads are retried by the harness, writes never are."""


@dataclass(frozen=True)
class ToolContext:
    """What the host knows about this call. The model never sees or sets any of it.

    `host` carries trusted application state such as the authenticated customer. `request_id` is set only
    while an approved write runs.
    """

    call_id: str
    signal: AbortSignal
    deadline: float
    host: Any = None
    request_id: str | None = None


@dataclass(frozen=True)
class Plan:
    """A write, checked and frozen before anyone is asked to approve it."""

    request_id: str
    summary: str
    details: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    payload: dict[str, Any]
    duration_ms: int = 0

    @property
    def is_error(self) -> bool:
        return not self.payload["ok"]

    def render(self, limit: int) -> str:
        return truncate_middle(json.dumps(self.payload, ensure_ascii=False), limit)


def failure(error: str, hint: str, **extra: Any) -> ToolResult:
    return ToolResult({"ok": False, "error": error, "hint": hint, **extra})


@dataclass(frozen=True)
class Tool:
    """`plan` runs before approval. It validates the write against live data and fixes its request id."""

    name: str
    description: str
    args_model: type[BaseModel]
    run: Callable[[Any, ToolContext], BaseModel | dict[str, Any]]
    side_effect: SideEffect = SideEffect.READ_LOCAL
    plan: Callable[[Any, ToolContext], Plan] | None = None
    timeout_s: float = 10.0
    max_result_chars: int = 4000
    max_calls_per_turn: int = 10
    exclusive: bool = False

    def __post_init__(self) -> None:
        if self.side_effect.writes and self.plan is None:
            raise ValueError(f"{self.name}: a write needs a plan step.")

    @property
    def writes(self) -> bool:
        return self.side_effect.writes

    def schema(self) -> dict[str, Any]:
        parameters = self.args_model.model_json_schema()
        for noise in ("title", "description"):
            parameters.pop(noise, None)
        for prop in parameters.get("properties", {}).values():
            prop.pop("title", None)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": parameters,
            },
        }


@dataclass(frozen=True)
class PreparedCall:
    """A call whose tool exists and whose arguments are valid."""

    call: ToolCall
    tool: Tool
    args: BaseModel
    request_id: str | None = None


class ToolRegistry:
    def __init__(self, tools: Sequence[Tool] = ()) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            self.add(tool)

    def tool(self, name: str, **options: Any) -> Callable[[Callable], Callable]:
        """Decorator. The docstring becomes the description, the first type hint becomes the schema."""

        def register(fn: Callable) -> Callable:
            hints = typing.get_type_hints(fn)
            names = list(inspect.signature(fn).parameters)
            args = hints.get(names[0]) if len(names) == 2 else None
            if not (inspect.isclass(args) and issubclass(args, BaseModel)) or not fn.__doc__:
                raise TypeError(
                    f"{name} needs a docstring and the signature (args: Model, context)."
                )
            self.add(Tool(name, " ".join(fn.__doc__.split()), args, fn, **options))
            return fn

        return register

    def add(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Tool {tool.name} is already registered.")
        self._tools[tool.name] = tool

    def __iter__(self):
        return iter(self._tools.values())

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name) or self._tools.get(_fold(name))

    def only(self, names: Sequence[str]) -> "ToolRegistry":
        """A narrower registry for a subagent."""
        return ToolRegistry([self._tools[name] for name in names])

    def schemas(self) -> list[dict[str, Any]]:
        return [tool.schema() for tool in self]

    def prepare(self, call: ToolCall) -> PreparedCall | ToolResult:
        """Check the name and arguments. A problem comes back as a result the model can act on."""
        tool = self.get(call.name)
        if tool is None:
            return self._unknown(call.name)
        try:
            args = tool.args_model.model_validate(parse_arguments(call.arguments))
        except ValidationError as error:
            problems = [
                f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}" for e in error.errors()
            ]
        except ValueError as error:
            problems = [f"arguments: {error}"]
        else:
            return PreparedCall(call, tool, args)
        return failure(
            "invalid_arguments", "Sửa tham số theo problems rồi gọi lại.", problems=problems
        )

    def _unknown(self, name: str) -> ToolResult:
        available = ", ".join(self._tools)
        if not name.strip():
            return failure("unknown_tool", f"Tên công cụ bị trống. Gọi được: {available}.")
        parts = sorted(_fold(name).split("_"))
        reordered = [known for known in self._tools if sorted(known.split("_")) == parts]
        close = reordered or difflib.get_close_matches(_fold(name), self._tools, n=1, cutoff=0.7)
        hint = f"Có phải ý bạn là {close[0]}? " if close else ""
        return failure("unknown_tool", f"{hint}Gọi được: {available}.")

    def context(self, prepared: PreparedCall, signal: AbortSignal, host: Any = None) -> ToolContext:
        deadline = time.monotonic() + prepared.tool.timeout_s
        return ToolContext(prepared.call.id, signal, deadline, host, prepared.request_id)

    def dispatch(
        self, batch: Sequence[PreparedCall], signal: AbortSignal | None = None, host: Any = None
    ) -> list[ToolResult]:
        """Run one step's calls and keep their order. Neighbouring reads run in parallel, a write runs alone."""
        signal = signal or AbortSignal()
        results: list[ToolResult] = []
        group: list[PreparedCall] = []

        def flush() -> None:
            running = [_Running(p, self.context(p, signal, host)) for p in group]
            results.extend(r.wait() for r in running)
            group.clear()

        for prepared in batch:
            alone = prepared.tool.writes or prepared.tool.exclusive
            if alone or len(group) == MAX_PARALLEL:
                flush()
            group.append(prepared)
            if alone:
                flush()
        flush()
        return results


def parse_arguments(raw: str) -> dict[str, Any]:
    """Accept a few common slips: a code fence, doubly encoded JSON, Python quotes, a trailing comma."""
    text = (raw or "").strip()
    if fenced := re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL):
        text = fenced.group(1)
    value: Any = text or "{}"
    for _ in range(2):
        if isinstance(value, str):
            value = _parse_literal(value)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("phải là một đối tượng JSON")
    return value


def _parse_literal(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError as error:
        try:
            return ast.literal_eval(text)  # Constants only, nothing runs.
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            raise ValueError(f"JSON không hợp lệ: {error}") from None


def _fold(name: str) -> str:
    return re.sub(r"[\s.-]+", "_", name.strip()).lower()


class _Running:
    """One call on its own thread, so timeouts and aborts do not depend on the tool's good will."""

    def __init__(self, prepared: PreparedCall, context: ToolContext) -> None:
        self._tool = prepared.tool
        self._args = prepared.args
        self._context = context
        self._started = time.monotonic()
        self._outcome: queue.SimpleQueue[ToolResult] = queue.SimpleQueue()
        self._skipped = context.signal.aborted
        if not self._skipped:
            threading.Thread(target=lambda: self._outcome.put(self._run()), daemon=True).start()

    def wait(self) -> ToolResult:
        if self._skipped:
            return self._timed(failure("aborted", "Đã dừng trước khi công cụ chạy.").payload)
        while True:
            try:
                return self._outcome.get(timeout=POLL_SECONDS)
            except queue.Empty:
                pass
            if self._context.signal.aborted:
                return self._abandoned("aborted", "Đã dừng theo yêu cầu.")
            if time.monotonic() >= self._context.deadline:
                return self._abandoned(
                    "timeout",
                    "Quá thời gian chờ. Không gọi lại y hệt. Báo khách là hiện chưa tra được.",
                )

    def _run(self) -> ToolResult:
        attempts = 1 if self._tool.writes else TRANSIENT_ATTEMPTS
        for attempt in range(1, attempts + 1):
            try:
                value = self._tool.run(self._args, self._context)
                if isinstance(value, BaseModel):
                    value = value.model_dump(mode="json")
                return self._timed({"ok": True, **value})
            except ToolError as error:
                return self._timed(failure(error.error, error.hint).payload)
            except Aborted:
                return self._abandoned("aborted", "Đã dừng theo yêu cầu.")
            except TransientToolError as error:
                log.warning("%s failed (%d/%d): %s", self._tool.name, attempt, attempts, error)
                if attempt < attempts:
                    left = max(0.0, self._context.deadline - time.monotonic())
                    time.sleep(min(0.1 * 2**attempt, left))
            except Exception:
                # The stack trace belongs in the operator log, never in the prompt.
                log.exception("%s crashed", self._tool.name)
                if self._tool.writes:
                    return self._abandoned("internal_error", "Công cụ ghi gặp lỗi.")
                return self._timed(failure("internal_error", DOWN).payload)
        return self._timed(failure("unavailable", DOWN).payload)

    def _abandoned(self, error: str, reason: str) -> ToolResult:
        if not self._tool.writes:
            return self._timed(failure(error, reason).payload)
        hint = f"{reason} Chưa rõ đã ghi hay chưa, phải đối soát trước khi gọi lại."
        return self._timed(failure("write_unknown", hint, cause=error).payload)

    def _timed(self, payload: dict[str, Any]) -> ToolResult:
        return ToolResult(payload, round((time.monotonic() - self._started) * 1000))
