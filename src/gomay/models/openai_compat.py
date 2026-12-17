"""Any OpenAI-compatible endpoint: FIT-AI, Deploy, OpenRouter, vLLM, Ollama.

Always streams, even when nobody watches. That makes a call abortable, bounds its total time and cuts a
runaway answer early. SDK retries are off so one place decides about calling again.
"""

import json
import time
from collections.abc import Iterator, Sequence
from typing import Any

import openai

from gomay.harness.abort import AbortSignal, iterate
from gomay.harness.text import estimate_request, estimate_tokens
from gomay.harness.types import Message, ModelReply, ToolCall, Usage

from .base import Listener, ModelError, ModelEvent, ModelInfo
from .errors import RETRYABLE, classify_error, explain, jittered_backoff, retry_after
from .repetition import is_runaway

REPETITION_CHECK_EVERY = 200  # characters


def render_messages(messages: Sequence[Message]) -> list[dict[str, Any]]:
    """Internal messages to API messages, the only place that knows the wire format.

    Neighbouring user messages (a follow-up, a summary) are joined, because some chat templates insist that
    user and assistant alternate.
    """
    rendered: list[dict[str, Any]] = []
    for message in messages:
        item = _render(message)
        if item["role"] == "user" and rendered and rendered[-1]["role"] == "user":
            rendered[-1]["content"] += f"\n\n{item['content']}"
        else:
            rendered.append(item)
    return rendered


def _render(message: Message) -> dict[str, Any]:
    if message.role == "tool":
        return {"role": "tool", "tool_call_id": message.tool_call_id, "content": message.content}
    if message.role == "assistant":
        rendered: dict[str, Any] = {"role": "assistant", "content": message.content}
        if message.tool_calls:
            rendered["tool_calls"] = [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.name, "arguments": c.arguments},
                }
                for c in message.tool_calls
            ]
        return rendered
    if message.context:
        # Changing facts travel with the newest message, so the system prompt still hits the cache.
        facts = json.dumps(message.context, ensure_ascii=False)
        return {
            "role": "user",
            "content": f"<harness_context>{facts}</harness_context>\n{message.content}",
        }
    return {"role": "user", "content": message.content}


class OpenAICompatModel:
    def __init__(
        self,
        info: ModelInfo,
        *,
        api_key: str,
        base_url: str,
        temperature: float = 0.0,
        request_timeout: float = 60.0,
        max_attempts: int = 4,
        max_wait: float = 65.0,  # A per-minute limit can ask for a full minute.
        extra_body: dict[str, Any] | None = None,
    ) -> None:
        self.info = info
        self._temperature = temperature
        self._request_timeout = request_timeout
        self._max_attempts = max_attempts
        self._max_wait = max_wait
        self._extra_body = extra_body
        self._client = openai.OpenAI(api_key=api_key, base_url=base_url, max_retries=0)
        self._unsupported: set[str] = set()  # Parameters this server refused.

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
        request: dict[str, Any] = {
            "model": self.info.name,
            "messages": [{"role": "system", "content": system}, *render_messages(messages)],
            "max_tokens": self.info.max_output_tokens,
            "temperature": self._temperature,
            "stream_options": {"include_usage": True},
        }
        if tools:
            request["tools"] = list(tools)
            request["tool_choice"] = "auto" if allow_tools else "none"
        if response_schema:
            request["response_format"] = {"type": "json_schema", "json_schema": response_schema}
        if self._extra_body:
            request["extra_body"] = self._extra_body

        signal = signal or AbortSignal()
        notify = listener or (lambda event: None)
        attempt = 0
        while True:
            attempt += 1
            signal.check()
            for name in self._unsupported:
                request.pop(name, None)
            try:
                reply = self._stream(request, deadline, signal, notify)
            except (openai.APIError, TimeoutError, _IncompleteStream) as error:
                if self._drop_rejected_parameter(error, request):
                    attempt -= 1
                    continue
                kind = (
                    "incomplete_stream"
                    if isinstance(error, _IncompleteStream)
                    else classify_error(error)
                )
                wait = retry_after(error)
                wait = jittered_backoff(attempt) if wait is None else wait
                out_of_time = deadline is not None and time.monotonic() + wait >= deadline
                if (
                    kind not in RETRYABLE
                    or attempt >= self._max_attempts
                    or wait > self._max_wait
                    or out_of_time
                ):
                    raise ModelError(
                        kind, f"{explain(kind, error)} (sau {attempt} lần gọi)"
                    ) from error
                notify(
                    ModelEvent(
                        "retry", {"attempt": attempt, "reason": kind, "wait_s": round(wait, 1)}
                    )
                )
                signal.sleep(wait)
                continue
            if reply.usage.input_tokens:
                return reply
            return self._with_estimated_usage(reply, system, tools, messages)

    def _drop_rejected_parameter(self, error: Exception, request: dict[str, Any]) -> bool:
        """Drop an optional parameter the server rejects, and remember it.

        Losing `response_format` is safe: callers validate the JSON with Pydantic anyway.
        """
        if getattr(error, "status_code", None) not in (400, 404, 422):
            return False
        text = f"{error} {getattr(error, 'body', None) or ''}".lower()
        hints = {
            "response_format": ("response_format", "json_schema", "guided", "structured output"),
            "stream_options": ("stream_options",),
        }
        for name, words in hints.items():
            if name in request and any(word in text for word in words):
                self._unsupported.add(name)
                return True
        return False

    def _stream(
        self, request: dict[str, Any], deadline: float | None, signal: AbortSignal, notify
    ) -> ModelReply:
        limit = time.monotonic() + self._request_timeout if deadline is None else deadline

        def chunks() -> Iterator[Any]:
            timeout = max(0.1, min(self._request_timeout, limit - time.monotonic()))
            with self._client.chat.completions.create(
                **request, stream=True, timeout=timeout
            ) as stream:
                yield from stream

        text, checked = "", 0
        calls: dict[int, dict[str, str]] = {}
        finish_reason = usage = None
        model = request["model"]
        for chunk in iterate(chunks, signal=signal, deadline=limit):
            model = chunk.model or model
            usage = getattr(chunk, "usage", None) or usage
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            finish_reason = choice.finish_reason or finish_reason
            for part in choice.delta.tool_calls or ():
                slot = calls.setdefault(part.index, {"id": "", "name": "", "arguments": ""})
                slot["id"] = part.id or slot["id"]
                if part.function:
                    slot["name"] += part.function.name or ""
                    slot["arguments"] += part.function.arguments or ""
            if choice.delta.content:
                text += choice.delta.content
                notify(ModelEvent("text", {"text": choice.delta.content}))
                if len(text) - checked >= REPETITION_CHECK_EVERY:
                    checked = len(text)
                    if is_runaway(text):
                        raise ModelError("repetition", explain("repetition", Exception()))
        if finish_reason is None:
            raise _IncompleteStream("stream ended without finish_reason")
        if finish_reason == "content_filter":
            raise ModelError("content_filter", explain("content_filter", Exception()))
        return ModelReply(
            text=text.strip(),
            tool_calls=tuple(
                ToolCall(
                    id=slot["id"] or f"call_{index}",
                    name=slot["name"],
                    arguments=slot["arguments"] or "{}",
                )
                for index, slot in sorted(calls.items())
            ),
            finish_reason=finish_reason,
            usage=self._usage(usage),
            model=model,
        )

    def _usage(self, raw: Any) -> Usage:
        details = getattr(raw, "prompt_tokens_details", None)
        return self._priced(
            getattr(raw, "prompt_tokens", 0) or 0,
            getattr(raw, "completion_tokens", 0) or 0,
            getattr(details, "cached_tokens", 0) or 0,
        )

    def _with_estimated_usage(self, reply: ModelReply, system, tools, messages) -> ModelReply:
        """Estimate when the server reports no tokens. Zero would switch off the token and cost budgets."""
        written = estimate_tokens(reply.text + "".join(call.arguments for call in reply.tool_calls))
        usage = self._priced(estimate_request(system, tools, messages), written)
        return ModelReply(reply.text, reply.tool_calls, reply.finish_reason, usage, reply.model)

    def _priced(self, input_tokens: int, output_tokens: int, cached_tokens: int = 0) -> Usage:
        info = self.info
        cached_price = info.input_price if info.cached_price is None else info.cached_price
        fresh_tokens = input_tokens - cached_tokens
        cost = (
            fresh_tokens * info.input_price
            + cached_tokens * cached_price
            + output_tokens * info.output_price
        )
        return Usage(1, input_tokens, cached_tokens, output_tokens, cost / 1_000_000)


class _IncompleteStream(Exception):
    pass
