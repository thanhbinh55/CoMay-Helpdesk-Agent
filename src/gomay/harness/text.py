"""Token estimates and truncation, after Pi `utils/estimate.ts` and Codex `utils/string/truncate.rs`."""

import json
import math
from collections.abc import Sequence
from typing import Any

from .types import Message

MESSAGE_OVERHEAD = 4  # Role tags and separators added by the chat template.


def estimate_tokens(text: str) -> int:
    """Pi counts 3.5 characters per token, which fits English. Vietnamese letters cost more.

    Overestimating only compacts a little early. Underestimating overflows the context window.
    """
    plain = sum(1 for char in text if char.isascii())
    return math.ceil(plain / 3.5 + (len(text) - plain) / 1.5)


def estimate_message(message: Message) -> int:
    text = message.content
    if message.context:
        text += json.dumps(message.context, ensure_ascii=False)
    for call in message.tool_calls:
        text += call.name + call.arguments
    return estimate_tokens(text) + MESSAGE_OVERHEAD


def estimate_request(
    system: str, tools: Sequence[dict[str, Any]], messages: Sequence[Message]
) -> int:
    fixed = estimate_tokens(system)
    if tools:
        fixed += estimate_tokens(json.dumps(list(tools), ensure_ascii=False))
    return fixed + sum(map(estimate_message, messages))


def truncate_middle(text: str, limit: int) -> str:
    """Keep two thirds from the head and one third from the tail, where conclusions and errors sit."""
    if len(text) <= limit:
        return text
    tail = limit // 3
    head = limit - tail
    return f"{text[:head]} …[đã cắt {len(text) - limit} ký tự]… {text[-tail:]}"
