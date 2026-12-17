"""Customer phrasings for each passage, written once by a model and stored with the documents.

Customers and policies use different words ("ngấm trà sữa" against "bị vào nước"). Document expansion
(doc2query) closes that gap when the index is built, so a search still makes no model call and stays
reproducible. Phrasings only help to find a passage. They are never shown, quoted or cited.

Rebuild after editing a document: `uv run --locked python -m gomay.helpdesk expand`.
"""

import hashlib
import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pydantic import Field, TypeAdapter, ValidationError

from gomay.contracts.base import Contract, Text

from .safety import find_instruction, find_private, has_live_data
from .text import find_skus, normalise

FILE = "questions.json"
STYLES = (
    "Nói chuyện đời thường, không dùng lại từ chính của đoạn văn.",
    "Kể một tình huống cụ thể, có chi tiết riêng, rồi hỏi.",
    "Gõ không dấu, ngắn, viết tắt và có lỗi chính tả như nhắn tin nhanh.",
    "Giọng miền Nam: hông, dzậy, tui, nha, xài, hư.",
    "Giọng miền Bắc: tớ, bác, ạ, thế, hỏng, bảo.",
    "Hỏi gián tiếp hoặc hỏi ngược: có bị sao không, thế có đúng không.",
)


class _Questions(Contract):
    questions: list[Text] = Field(min_length=1, max_length=6)


class _Cached(Contract):
    content: Text
    questions: list[Text]


def digest(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()[:12]


def load_questions(
    directory: Path, contents: dict[str, str], skus: dict[str, str | None] | None = None
) -> dict[str, list[str]]:
    """Phrasings whose passage still has the text they were written for."""
    file = directory / FILE
    if not file.is_file():
        return {}
    try:
        stored = TypeAdapter(dict[str, _Cached]).validate_json(file.read_bytes())
    except ValidationError as err:
        raise ValueError(f"{file.name} · Dữ liệu câu hỏi không hợp lệ.") from err
    skus = skus or {}
    return {
        ref: [q for q in entry.questions if _usable(q, skus.get(ref))]
        for ref, entry in stored.items()
        if ref in contents and entry.content == digest(contents[ref])
    }


def _ask(
    model_call: Callable[[str, dict], dict], chunk, others: list[str], style: str
) -> list[str]:
    payload = {
        "task": "Viết 4 tin nhắn khác nhau mà khách của cửa hàng bàn phím sẽ gửi, và `passage` trả lời đúng.",
        "rules": [
            f"Phong cách: {style}",
            "Chỉ hỏi điều `passage` trả lời được. Các đoạn trong `others` không trả lời được câu hỏi này.",
            "Bốn tin nhắn phải khác nhau về tình huống và từ ngữ.",
            "Không nhắc tới tài liệu. Không ghi số điện thoại, mã đơn hay tên người.",
        ],
        "output": {"questions": ["string", "string", "string", "string"]},
        "data": {"topic": chunk.title, "passage": chunk.passage.content, "others": others},
    }
    try:
        return _Questions.model_validate(model_call("expand_passage", payload)).questions
    except (ValidationError, RuntimeError):
        return []


def _usable(question: str, sku: str | None) -> bool:
    foreign = sku and set(find_skus(question)) - {sku}
    return bool(question.strip()) and not (
        foreign or find_instruction(question) or find_private(question) or has_live_data(question)
    )


def build_questions(chunks: list, model_call: Callable[[str, dict], dict]) -> dict[str, dict]:
    jobs = [(c, style) for c in chunks for style in STYLES]

    def run(job):
        chunk, style = job
        others = [c.passage.content for c in chunks if c.title == chunk.title and c is not chunk]
        return _ask(model_call, chunk, others, style)

    with ThreadPoolExecutor(4) as pool:  # FIT-AI allows four requests at a time.
        replies = list(pool.map(run, jobs))
    result: dict[str, dict] = {}
    for (chunk, _), questions in zip(jobs, replies):
        entry = result.setdefault(
            chunk.passage.chunk_id, {"content": digest(chunk.passage.content), "questions": {}}
        )
        for question in questions:
            question = " ".join(question.split())
            if _usable(question, chunk.passage.sku):
                entry["questions"].setdefault(normalise(question), question)
    return {
        ref: {"content": e["content"], "questions": list(e["questions"].values())}
        for ref, e in result.items()
    }


def save_questions(directory: Path, questions: dict[str, dict]) -> Path:
    file = directory / FILE
    file.write_text(json.dumps(questions, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return file
