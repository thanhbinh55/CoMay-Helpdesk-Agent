"""Classify a failure before deciding whether to retry.

From Hermes `error_classifier.py` and `retry_utils.py`, with the overflow and quota patterns of Pi
(`utils/overflow.ts`, `utils/retry.ts`). Only patterns of gateways this adapter can meet are kept: OpenAI,
LiteLLM, vLLM, OpenRouter, Ollama, DashScope.
"""

import random
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import openai

RETRYABLE = frozenset({"rate_limit", "overloaded", "server_error", "timeout", "incomplete_stream"})

HELP = {
    "auth": "API key sai, đã hết hạn hoặc không có quyền dùng model này; kiểm tra API_KEY trong .env",
    "quota_exhausted": "đã hết hạn mức hoặc số dư của API key (key FIT-AI khôi phục lúc 07:00 sáng giờ Việt Nam)",
    "rate_limit": "gửi quá nhiều yêu cầu cùng lúc",
    "overloaded": "máy chủ LLM đang quá tải",
    "server_error": "máy chủ LLM đang lỗi",
    "timeout": "không kết nối được tới máy chủ LLM hoặc quá thời gian chờ",
    "incomplete_stream": "kết nối tới máy chủ LLM bị đứt giữa chừng",
    "certificate": "chứng chỉ TLS của máy chủ LLM không hợp lệ",
    "context_overflow": "hội thoại dài hơn context window của model",
    "model_not_found": "model không tồn tại hoặc key không được phép dùng",
    "content_filter": "nhà cung cấp LLM từ chối nội dung này",
    "repetition": "model rơi vào vòng lặp sinh chữ",
}

_OVERFLOW = re.compile(
    r"prompt (?:is )?too long|exceeds the context window|context window exceeded|context[_ ]length[_ ]exceeded"
    r"|exceeds (?:the )?(?:model'?s )?maximum context length|maximum context length is [\d,]+"
    r"|longer than the model'?s context length|exceeds the available context size"
    r"|range of input length should be|reduce the length of the messages",
    re.IGNORECASE,
)
_QUOTA = re.compile(
    r"budget has been exceeded|exceeded ?budget|out of budget|insufficient_quota|quota exceeded|usage limit reached"
    r"|billing|insufficient (?:credits|balance)|check your account balance",
    re.IGNORECASE,
)
_THROTTLED = re.compile(
    r"rate.?limit|too many requests|rate increased too quickly|slow_down", re.IGNORECASE
)
_OVERLOADED = re.compile(
    r"overloaded|server_busy|currently busy|at capacity|high demand", re.IGNORECASE
)
_NO_MODEL = re.compile(
    r"model.{0,60}(?:not found|does not exist|not exist)|invalid model|key not allowed to access model"
    r"|model_not_found",
    re.IGNORECASE,
)
_FILTERED = re.compile(r"content[_ ]?(?:filter|policy)|data_inspection_failed", re.IGNORECASE)


def classify_error(error: Exception) -> str:
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, openai.APIConnectionError):  # APITimeoutError included.
        cause = f"{error} {error.__cause__}"
        return "certificate" if "CERTIFICATE_VERIFY_FAILED" in cause else "timeout"
    if not isinstance(error, openai.APIError):
        return "unknown"
    # `body` keeps the server message, `str(error)` adds the HTTP status.
    text = f"{error} {getattr(error, 'body', None) or ''}"
    status = getattr(error, "status_code", None)
    # Order matters: an empty quota and a burst are both 429. 402 and 405 (Deploy) mean no money left.
    if status in (402, 405) or _QUOTA.search(text):
        return "quota_exhausted"
    if status == 429 or _THROTTLED.search(text):
        return "rate_limit"
    if status == 413 or _OVERFLOW.search(text):
        return "context_overflow"
    if _NO_MODEL.search(text):
        return "model_not_found"
    if status in (401, 403):
        return "auth"
    if _FILTERED.search(text):
        return "content_filter"
    if status in (503, 529) or _OVERLOADED.search(text):
        return "overloaded"
    if status is None or status in (408, 409) or status >= 500:
        return "server_error"  # No status: the server reported it inside the stream.
    return "bad_request"


def explain(kind: str, error: Exception) -> str:
    return HELP.get(kind) or re.sub(r"\s+", " ", str(error))[:300]


def jittered_backoff(attempt: int, *, base: float = 1.0, cap: float = 20.0) -> float:
    """Exponential up to `cap`, plus up to half at random so clients do not return together."""
    delay = min(base * 2 ** (attempt - 1), cap)
    return delay + random.uniform(0, 0.5 * delay)


_WAIT_TEXT = re.compile(
    r"(?:try again|retry|resets?)\s+(?:in|after)\s+(?:(\d+)\s*h[a-z]*\s*)?(?:(\d+)\s*m(?!s)[a-z]*\s*)?"
    r"(?:(\d+(?:\.\d+)?)\s*s[a-z]*)?(?:(\d+)\s*ms)?",
    re.IGNORECASE,
)


def retry_after(error: Exception) -> float | None:
    """Seconds the server asked for: `retry-after-ms`, `retry-after` (number or HTTP date) or its prose."""
    headers = getattr(getattr(error, "response", None), "headers", None) or {}
    for name, scale in (("retry-after-ms", 0.001), ("retry-after", 1.0)):
        try:
            return max(0.0, float(headers[name]) * scale)
        except (KeyError, ValueError):
            pass
    if "retry-after" in headers:
        try:
            when = parsedate_to_datetime(headers["retry-after"])
            return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError):
            pass
    match = _WAIT_TEXT.search(str(error))
    if match and any(match.groups()):
        hours, minutes, seconds, millis = (float(group or 0) for group in match.groups())
        return hours * 3600 + minutes * 60 + seconds + millis / 1000
    return None
