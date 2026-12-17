"""Stop rules checked by code. The model is never asked whether it is done.

From Hermes (`iteration_budget.py`, `tool_guardrails.py`), Codex (`rollout_budget.rs`, a ceiling for the
whole conversation) and DeepSeek Harness (`guard/repeat-tool-reminder`, warn before blocking). Hermes keeps
reminding a model that repeats itself. Here the third identical call ends the turn. Hermes' separate cycle
detector (A, B, A, B) is not needed: the no-progress signal catches those cycles at the same step.
"""

import json
import math
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from .plugin import Amend, CallRecord, Plugin, RunState, Stop, StopReason
from .tools import Tool, ToolResult, failure

STUB_MIN_CHARS = 400


@dataclass
class Budget(Plugin):
    """Ceilings for one turn, and optionally for the conversation. None means no limit.

    `grace_call`: when steps run out, allow one last call without tools so the model can sum up what it
    found. The turn still ends as out of budget.
    """

    max_steps: int | None = 8
    max_model_calls: int | None = None  # Counts triage, reviews and retries as well as steps.
    max_tool_calls: int | None = 12
    max_tokens: int | None = 120_000
    max_seconds: float | None = 120
    max_cost_usd: float | None = None
    max_session_cost_usd: float | None = None
    warn_ratio: float = 0.75
    grace_call: bool = True

    def on_run_start(self, run: RunState) -> None:
        self._warned = False
        self._grace: Stop | None = None
        # Adapters and tools see this deadline, so one hanging call cannot outlive the budget.
        run.deadline = None if self.max_seconds is None else run.started + self.max_seconds

    def check_stop(self, run: RunState) -> Stop | None:
        if self._grace:
            return self._grace
        spent = run.usage
        hard = (
            ("model_calls", spent.requests, self.max_model_calls, "lời gọi model"),
            ("tokens", spent.total_tokens, self.max_tokens, "token"),
            ("seconds", round(time.monotonic() - run.started, 1), self.max_seconds, "giây"),
            ("cost", round(spent.cost_usd, 6), self.max_cost_usd, "USD"),
            (
                "session_cost",
                round(run.session.usage.cost_usd, 6),
                self.max_session_cost_usd,
                "USD cả hội thoại",
            ),
        )
        soft = (
            ("tool_calls", len(run.calls), self.max_tool_calls, "lời gọi công cụ"),
            ("steps", run.step, self.max_steps, "bước"),
        )
        for code, used, limit, unit in hard:
            if limit is not None and used >= limit:
                return Stop(StopReason.BUDGET, code, f"đã dùng {used}/{limit} {unit}")
        for code, used, limit, unit in soft:
            if limit is None or used < limit:
                continue
            stop = Stop(StopReason.BUDGET, code, f"đã dùng {used}/{limit} {unit}")
            if not self.grace_call:
                return stop
            self._grace = stop
            run.allow_tools = False
            run.session.append(
                "harness.message",
                content=f"Đã hết số {unit} cho phép. Không gọi công cụ nữa. Trả lời khách bằng dữ liệu đã có và "
                "nói rõ phần nào chưa làm được.",
            )
            return None
        return None

    def before_tool(self, run: RunState, tool: Tool, signature: str) -> ToolResult | None:
        # One step may propose many calls at once, so the ceiling must hold inside a step too.
        planned = sum(
            1 for e in run.session.events if e.turn == run.session.turn and e.type == "tool.started"
        )
        if self.max_tool_calls is not None and planned > self.max_tool_calls:
            return failure(
                "tool_budget", "Đã hết số lời gọi công cụ của lượt này. Trả lời bằng dữ liệu đã có."
            )
        return None

    def after_tool(self, run: RunState, record: CallRecord) -> Amend | None:
        if self._warned or self.max_steps is None or self.max_steps < 4:
            return None
        if run.step < math.ceil(self.max_steps * self.warn_ratio):
            return None
        self._warned = True
        return Amend(
            f"Đã dùng {run.step}/{self.max_steps} bước. Ưu tiên trả lời bằng dữ liệu đã có."
        )

    def on_final(self, run: RunState, text: str) -> Stop | None:
        if self._grace is None:
            return None
        return Stop(self._grace.reason, self._grace.code, self._grace.detail, answer=text)


@dataclass
class LoopGuard(Plugin):
    """Three signs of a loop, all counted in steps:

    1. same action: the same tool and arguments again within `window` steps
    2. same observation: different arguments, identical result
    3. no progress: `stall_at` steps in a row without a new fact

    Steps rather than calls, because several calls in one step are one decision: asking about four missing
    products rightly gives four equal answers. `Tool.max_calls_per_turn` stops a model from scanning data by
    stuffing one step. A successful write resets the counters, since reading again now makes sense.
    """

    stop_at: int = 3
    window: int = 8
    stall_at: int = 3

    def __post_init__(self) -> None:
        if self.stop_at < 2 or self.stall_at < 2 or self.window < self.stop_at:
            raise ValueError("stop_at and stall_at need at least 2, window at least stop_at.")

    def on_run_start(self, run: RunState) -> None:
        self._stop: Stop | None = None
        self._counts: Counter[str] = Counter()
        self._since = 0

    def before_tool(self, run: RunState, tool: Tool, signature: str) -> ToolResult | None:
        self._counts[tool.name] += 1
        if self._counts[tool.name] > tool.max_calls_per_turn:
            limit = tool.max_calls_per_turn
            detail = f"{tool.name} bị gọi quá {limit} lần"
            self._stop = self._stop or Stop(StopReason.LOOP, "too_many_calls", detail)
            return failure("too_many_calls", f"Mỗi lượt chỉ gọi {tool.name} được {limit} lần.")
        times = len(self._steps(run, lambda r: (r.name, r.signature) == (tool.name, signature))) + 1
        if times < self.stop_at:
            return None
        self._repeated(tool.name, signature, times)
        return failure("loop_detected", f"Lần thứ {times} gọi y hệt nên không chạy nữa.")

    def after_tool(self, run: RunState, record: CallRecord) -> Amend | None:
        if record.writes and not record.result.is_error:
            self._since = run.step
            return None
        if self._stop:
            return None
        action = (record.name, record.signature)
        same_action = self._steps(run, lambda r: (r.name, r.signature) == action)
        # Malformed calls never reach before_tool, so they are counted here.
        if len(same_action) >= self.stop_at:
            self._repeated(*action, len(same_action))
            return None
        seen = fingerprint(record.result)
        same_result = self._steps(
            run, lambda r: r.name == record.name and fingerprint(r.result) == seen
        )
        if len(same_action) > 1:
            note = (
                f"Đây là lần thứ {len(same_action)} gọi {record.name} với tham số y hệt. Dùng kết quả đã có, "
                f"đổi cách làm hoặc trả lời khách. Lần thứ {self.stop_at} sẽ bị dừng."
            )
            # A long result the model already has is not worth sending twice.
            repeated = len(same_result) > 1 and len(seen) >= STUB_MIN_CHARS
            stub = (
                f"Giống hệt kết quả ở bước {min(same_result)}, xem lại ở trên."
                if repeated
                else None
            )
            return Amend(note, stub)
        if len(same_result) >= self.stop_at:
            failed = record.result.is_error
            self._stop = Stop(
                StopReason.STUCK if failed else StopReason.LOOP,
                "repeated_failure" if failed else "repeated_observation",
                f"{record.name} trả kết quả giống hệt ở {len(same_result)} bước dù tham số khác nhau",
            )
        elif len(same_result) > 1:
            return Amend("Tham số khác nhưng kết quả giống hệt lần trước. Đừng thử thêm biến thể.")
        return None

    def check_stop(self, run: RunState) -> Stop | None:
        return self._stop or self._stalled(run)

    def _repeated(self, name: str, signature: str, times: int) -> None:
        self._stop = Stop(
            StopReason.LOOP, "repeated_action", f"{name}({signature}) lặp lại lần thứ {times}"
        )

    def _steps(self, run: RunState, match: Callable[[CallRecord], bool]) -> set[int]:
        oldest = max(run.step - self.window, self._since)
        return {r.step for r in run.calls if r.step > oldest and match(r)}

    def _stalled(self, run: RunState) -> Stop | None:
        facts: set[tuple[str, str]] = set()
        progress = self._since
        for record in run.calls:
            fact = (record.name, fingerprint(record.result))
            if record.step > self._since and not record.result.is_error and fact not in facts:
                facts.add(fact)
                progress = record.step
        idle = [r for r in run.calls if r.step > progress]
        steps = {r.step for r in idle}
        if len(steps) < self.stall_at:
            return None
        reason = StopReason.STUCK if all(r.result.is_error for r in idle) else StopReason.LOOP
        return Stop(reason, "no_progress", f"{len(steps)} bước liền không có dữ kiện mới")


def fingerprint(result: ToolResult) -> str:
    """Result identity. Call ids differ on every call and say nothing new."""
    payload = {k: v for k, v in result.payload.items() if k != "call_id"}
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)
