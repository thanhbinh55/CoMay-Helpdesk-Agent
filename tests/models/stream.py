"""Build the chunks of one streamed reply."""


def sse(*pieces, finish="stop", calls=(), usage=(50, 10)):
    """One streamed reply: `pieces` are text parts, `calls` are tool call fragments."""

    def chunk(delta, finish_reason=None):
        return {
            "id": "x",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "Qwen-27B",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
        }

    chunks = [chunk({"role": "assistant", "content": ""})]
    chunks += [chunk({"content": piece}) for piece in pieces]
    chunks += [chunk({"tool_calls": [part]}) for part in calls]
    if finish:
        chunks.append(chunk({}, finish))
    if usage:
        total = {
            "prompt_tokens": usage[0],
            "completion_tokens": usage[1],
            "total_tokens": sum(usage),
        }
        chunks.append({**chunk({}), "choices": [], "usage": total})
    return chunks
