"""Keep history inside the context window (module 04).

From DeepSeek Harness (`compaction-basic`, `compaction-tool-result-pruner`) and the Codex handoff prompt.
When space runs low: shorten old tool results for free, then let the model summarise old turns, and if that
fails stitch a plain digest. The current turn is never touched and a tool call never loses its result.
"""

import logging
from dataclasses import asdict, dataclass

from gomay.models.base import ModelError

from .plugin import Plugin, RunState
from .session import Entry
from .text import estimate_message, estimate_request, truncate_middle
from .types import Message

log = logging.getLogger(__name__)

INSTRUCTION = """\
[harness] Hội thoại sắp đầy bộ nhớ. Hãy viết bản bàn giao để trợ lý khác tiếp tục phục vụ khách này mà không phải \
hỏi lại. Không gọi công cụ, không chào hỏi, chỉ viết bản bàn giao, gồm:
- Mục tiêu của khách, kể cả điều kiện như "nếu hết hàng", việc đã xong và việc còn dở.
- Mã đơn, mã sản phẩm, mã yêu cầu, mã giao dịch đã nhắc tới: chép nguyên văn.
- Dữ kiện đã tra được và mã nguồn trích dẫn dạng [doi-tra#1]. Ghi rõ tồn kho, trạng thái đơn cần tra lại.
- Bước đang chờ, điều đã nói hoặc đã hẹn với khách, bước sửa lỗi đã thử.
Nếu phía trên có bản tóm tắt cũ thì gộp những ý còn đúng."""


@dataclass
class ContextManager(Plugin):
    """Compact above `threshold_ratio` of the window, or when the output would no longer fit."""

    threshold_ratio: float = 0.75
    retain_ratio: float = 0.16
    max_history_tokens: int | None = None
    retain_tokens: int | None = None
    headroom: int = 4_000
    prune_chars: int = 600
    keep_tool_results: int = 4

    def on_run_start(self, run: RunState) -> None:
        self._condensed = False

    def before_model(self, run: RunState) -> None:
        if self._condensed or self.measure(run) < self._threshold(run):
            return
        self.prune(run)
        if self.measure(run) >= self._threshold(run):
            self._condensed = True  # At most once per turn: each summary costs a model call.
            retain = self.retain_tokens or int(run.model.info.context_window * self.retain_ratio)
            self.compact(run, retain_tokens=retain)

    def on_model_error(self, run: RunState, error: ModelError) -> bool:
        """The estimate was low and the server overflowed. Cannot loop: later there is nothing to drop."""
        if error.kind != "context_overflow":
            return False
        pruned = self.prune(run)
        return self.compact(run) or pruned

    def measure(self, run: RunState) -> int:
        """Tokens of the next request: the server's last count plus an estimate of what came after."""
        session = run.session
        if session.measured is None:
            return estimate_request(run.system, run.tool_schemas, session.messages)
        tokens, seq = session.measured
        return tokens + sum(estimate_message(e.message) for e in session.entries if e.seq > seq)

    def prune(self, run: RunState) -> bool:
        results = [e for e in run.session.entries if e.message.role == "tool"]
        contents = {
            str(e.seq): truncate_middle(e.message.content, self.prune_chars // 2)
            for e in results[: -self.keep_tool_results]
            if len(e.message.content) > self.prune_chars
        }
        if contents:
            run.session.append("history.pruned", contents=contents)
        return bool(contents)

    def compact(self, run: RunState, *, retain_tokens: int = 0) -> bool:
        """Replace old turns with a summary. False when there is nothing to replace."""
        old = self._compactable(run.session.entries, retain_tokens)
        if not old:
            return False
        before = sum(estimate_message(e.message) for e in old)
        summary, source, usage = self._summarize(run, old, before)
        run.session.append(
            "history.compacted",
            summary=summary,
            source=source,
            messages=len(old),
            tokens_before=before,
            tokens_after=estimate_message(Message("user", summary)),
            usage=usage,
        )
        return True

    def _threshold(self, run: RunState) -> int:
        info = run.model.info
        room = info.context_window - info.max_output_tokens - self.headroom
        ceiling = self.max_history_tokens or room
        return int(min(info.context_window * self.threshold_ratio, room, ceiling))

    @staticmethod
    def _compactable(entries: list[Entry], retain_tokens: int) -> list[Entry]:
        """The head of history, always cut between turns."""
        cut = kept = 0
        for index in range(len(entries) - 1, 0, -1):
            kept += estimate_message(entries[index].message)
            if entries[index].turn != entries[index - 1].turn:
                cut = index
                if kept >= retain_tokens:
                    break
        # A lone old summary (turn 0) gains nothing from another pass.
        return entries[:cut] if cut > 1 or (cut == 1 and entries[0].turn != 0) else []

    def _summarize(self, run: RunState, old: list[Entry], before: int) -> tuple[str, str, dict]:
        # Same system prompt, tools and head of history, so the server reuses its prefix cache.
        messages = [*(e.message for e in old), Message("user", INSTRUCTION)]
        usage: dict = {}
        try:
            reply = run.model.complete(
                run.system,
                messages,
                tools=run.tool_schemas,
                allow_tools=False,
                deadline=run.deadline,
                signal=run.signal,
            )
            usage = asdict(reply.usage)
            fits = estimate_message(Message("user", reply.text)) < before
            if reply.text and reply.finish_reason == "stop" and fits:
                return reply.text, "model", usage
            log.warning("Unusable summary (finish_reason=%s)", reply.finish_reason)
        except ModelError as error:
            log.warning("Could not summarise with the model: %s", error)
        return _digest(old), "rules", usage


def _digest(entries: list[Entry]) -> str:
    """Customer and shop lines, shortened, newest forty."""
    lines = [
        f"{'Khách' if e.message.role == 'user' else 'Shop'}: "
        f"{truncate_middle(' '.join(e.message.content.split()), 240)}"
        for e in entries
        if e.message.role != "tool" and e.message.content
    ]
    return "\n".join(lines[-40:])
