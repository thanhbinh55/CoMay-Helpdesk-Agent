"""Policy search with sources (module 06).

Index: one passage per `## doc#n` section, with SKU, version and support tags kept beside the text.
Query: scope filter, BM25 and vectors in parallel (five each), reciprocal rank fusion, then three
passages. `variant="rerank"` reorders the same candidates and can never add a source.

`search_policy` is a single pass so Recall@3 measures retrieval alone. The one allowed rewrite lives
in `research.py`.
"""

import datetime as dt
import math
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Literal

from gomay.contracts.knowledge import Passage

from .concepts import SCOPES, SYMPTOMS, find_concepts
from .embedding import Embedder, cosine, embedders_from_env
from .expand import load_questions
from .rerank import rerank
from .safety import ORDER_ID, find_instruction, find_private, has_live_data, strip_instructions
from .text import find_skus, folded_words, has_accents, words

Variant = Literal["base", "rerank"]
Reranker = Callable[[str, str | None, list["Chunk"]], list["Chunk"]]

POLICY_DIR = Path(__file__).resolve().parents[3] / "data/policies"
TOP_K = 3
PER_INDEX = 5
RRF_K = 60
# Share of the query's informative words a passage must contain to count as evidence. Hermes uses the
# same partial tier (0.34) to decide whether a tool search hit is real.
MIN_COVERAGE = 0.34

_TAG_LINE = re.compile(r"(?:`[a-z_]+: [^`]+`\s*)+")
_TAG = re.compile(r"`([a-z_]+): ([^`]+)`")
_HEADER = re.compile(r"# (?P<title>.+?) · (?P<version>v[0-9]+)$")
_CHUNK_TAGS = {"sku", "symptom", "step", "scope", "after"}

# Function words, folded. Content words that only look like these keep their signal in bigrams.
_STOP = frozenset(
    "a ah anh ban bi bo cac cai can cho chi co con cua da dang de den do duoc em gi gium giup ha hay "
    "hoi kia khi khong la lai lam len luc ma minh moi mot muon nao nay neu nha nhe nhu nhung nua "
    "o oi phai ra roi sao se shop tai the thi toi trong tu va vao vay ve voi vua xin y".split()
)


@dataclass(frozen=True)
class Chunk:
    passage: Passage
    title: str
    source: str
    tags: dict[str, str] = field(default_factory=dict)
    concepts: frozenset[str] = frozenset()
    questions: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        """Title plus content, so a short passage still carries its topic into the index."""
        return f"{self.title}. {self.passage.content}"


def tokenize(text: str) -> list[str]:
    """Folded unigrams and bigrams, plus the accented form when the writer used accents.

    Vietnamese words are often two syllables ("bảo hành"), so bigrams carry most of the meaning.
    Accented forms separate "đổi" from "đợi" without hurting customers who type without accents.
    """
    folded = folded_words(text)
    tokens = [w for w in folded if w not in _STOP]
    tokens += [f"{a}_{b}" for a, b in zip(folded, folded[1:]) if not (a in _STOP and b in _STOP)]
    if has_accents(text):
        tokens += [f"={w}" for w, f in zip(words(text), folded) if w != f and f not in _STOP]
    return tokens


class BM25:
    def __init__(self, documents: list[str], k1: float = 1.2, b: float = 0.75):
        self.k1, self.b = k1, b
        self.rows = [Counter(tokenize(d)) for d in documents]
        self.sizes = [sum(r.values()) for r in self.rows]
        self.mean = sum(self.sizes) / len(self.sizes) if any(self.sizes) else 1.0
        seen = Counter(t for r in self.rows for t in r)
        total = len(documents)
        self.idf = {t: math.log(1 + (total - n + 0.5) / (n + 0.5)) for t, n in seen.items()}
        self.unseen = math.log(1 + (total + 0.5) / 0.5)

    def score(self, query: list[str], index: int) -> float:
        row, size = self.rows[index], self.sizes[index]
        norm = self.k1 * (1 - self.b + self.b * size / self.mean)
        return sum(
            self.idf[t] * row[t] * (self.k1 + 1) / (row[t] + norm)
            for t in dict.fromkeys(query)
            if t in row
        )

    def coverage(self, query: list[str], index: int) -> float:
        """How much of the query's information the passage contains, from 0 to 1."""
        wanted = {t: self.idf.get(t, self.unseen) for t in query if "_" not in t and t[0] != "="}
        total = sum(wanted.values())
        return sum(w for t, w in wanted.items() if t in self.rows[index]) / total if total else 0.0


def _tags(line: str, location: str) -> dict[str, str]:
    entries = _TAG.findall(line)
    if not _TAG_LINE.fullmatch(line) or len(entries) != len(dict(entries)):
        raise ValueError(f"{location} · Nhãn trùng hoặc sai định dạng.")
    return dict(entries)


def _validate_tags(key: str, tags: dict[str, str], text: str) -> None:
    if unknown := tags.keys() - _CHUNK_TAGS:
        raise ValueError(f"{key} · Nhãn chưa hỗ trợ: {', '.join(sorted(unknown))}.")
    sku = tags.get("sku")
    models = set(find_skus(text))
    if (sku and (not re.fullmatch(r"[A-Z]{2}[0-9]{2}", sku) or models - {sku})) or (
        not sku and len(models) == 1
    ):
        raise ValueError(f"{key} · Mã sản phẩm không khớp với đoạn.")
    if tags.keys() - {"sku"} and (
        tags.get("symptom") not in SYMPTOMS
        or not re.fullmatch("[a-z_]+", tags.get("step", ""))
        or ("scope" in tags and tags["scope"] not in SCOPES)
    ):
        raise ValueError(f"{key} · Nhãn hướng dẫn không hợp lệ.")


def in_scope(passage: Passage, scope: set[str]) -> bool:
    if passage.sku:
        return passage.sku in scope
    # Shared compatibility tables explicitly name all the models they cover.
    models = set(find_skus(passage.content))
    return not models or scope <= models


def load_chunks(directory: Path, as_of: dt.date | None = None) -> tuple[list[Chunk], dict]:
    """Read approved customer documents. Returns the chunks and the sentences that were removed."""
    chunks: list[Chunk] = []
    removed: dict[str, tuple[str, ...]] = {}
    seen: set[str] = set()
    for file in sorted(directory.glob("*.md")):
        head, *sections = file.read_text(encoding="utf-8").split("\n## ")
        title_line, *rest = head.strip().split("\n")
        header = _HEADER.fullmatch(title_line.strip())
        if not header:
            raise ValueError(f"{file.name} · Dòng đầu cần dạng `# Tên · v1`.")
        about = _tags("\n".join(rest).strip(), file.name)
        if about.keys() != {"status", "audience", "effective"} or not sections:
            raise ValueError(f"{file.name} · Thiếu đoạn hoặc sai nhãn tài liệu.")
        if about["status"] != "active" or about["audience"] != "customer":
            continue
        try:
            effective = dt.date.fromisoformat(about["effective"])
        except ValueError as err:
            raise ValueError(f"{file.name} · Ngày hiệu lực không hợp lệ.") from err
        if effective > (as_of or dt.date.today()):
            continue
        title = header["title"]
        if has_live_data(title) or find_private(title) or find_instruction(title):
            raise ValueError(f"{file.name} · Tiêu đề không hợp lệ.")
        line = head.count("\n") + 2
        for number, section in enumerate(sections, 1):
            source, line = f"{file.name}:{line}", line + section.count("\n") + 1
            key, _, body = section.strip().partition("\n")
            key = key.strip()
            if key != f"{file.stem}#{number}" or key in seen:
                raise ValueError(f"{file.name} · Mã đoạn {key!r} sai thứ tự hoặc bị trùng.")
            seen.add(key)
            first, _, after = body.strip().partition("\n")
            tags = {}
            if first.startswith("`"):
                tags, body = _tags(first.strip(), key), after
            if not body.strip() or re.search(r"`[a-z_]+:", body):
                raise ValueError(f"{key} · Đoạn trống hoặc nhãn sai vị trí.")
            if has_live_data(body) or find_private(body):
                raise ValueError(f"{key} · Không lập chỉ mục mã đơn, tồn kho hoặc dữ liệu cá nhân.")
            cleaned = strip_instructions(body)
            if cleaned.removed:
                removed[key] = cleaned.removed
            if not cleaned.text:
                continue
            _validate_tags(key, tags, cleaned.text)
            passage = Passage(
                chunk_id=key,
                version=header["version"],
                content=" ".join(cleaned.text.split()),
                sku=tags.pop("sku", None),
            )
            # The title names the topic that a short passage leaves out: "Đổi trả" for "7 ngày".
            concepts = set(find_concepts(f"{title}. {passage.content}"))
            if "symptom" in tags:
                concepts.add(tags["symptom"])
            chunks.append(Chunk(passage, title, source, tags, frozenset(concepts)))
    questions = load_questions(
        directory,
        {c.passage.chunk_id: c.passage.content for c in chunks},
        {c.passage.chunk_id: c.passage.sku for c in chunks},
    )
    return [
        replace(c, questions=tuple(questions.get(c.passage.chunk_id, ()))) for c in chunks
    ], removed


class Policies:
    def __init__(
        self,
        directory: Path = POLICY_DIR,
        *,
        variant: Variant = "base",
        embedders: list[Embedder] | None = None,
        reranker: Reranker = rerank,
        as_of: dt.date | None = None,
    ):
        self.variant = variant
        self.index, self.removed = load_chunks(Path(directory), as_of)
        self.by_id = {c.passage.chunk_id: c for c in self.index}
        self.embedders = embedders_from_env() if embedders is None else embedders
        self.reranker = reranker
        # One lexical document per passage, one vector per phrasing. A question is close to a passage
        # when it is close to any single way of asking for it.
        self.bm25 = BM25([" ".join([c.text, *c.questions]) for c in self.index])
        views = [(i, text) for i, c in enumerate(self.index) for text in (c.text, *c.questions)]
        self.owners = [i for i, _ in views]
        self.vectors = [e.fit([text for _, text in views]) for e in self.embedders]

    @property
    def embedding_model_id(self) -> str:
        """Goes into the eval manifest."""
        return "+".join(e.model_id for e in self.embedders)

    @property
    def chunks(self) -> list[Passage]:
        return [c.passage for c in self.index]

    def open(self, ref: str) -> Chunk:
        """Resolve a citation such as `doi-tra#1` to its real passage and file position."""
        if ref not in self.by_id:
            raise KeyError(f"Không có đoạn {ref}.")
        return self.by_id[ref]

    def filtered(self, passages: list[Passage]) -> dict[str, tuple[str, ...]]:
        """Planted instructions dropped from these passages, for the host to audit (I01)."""
        return {
            p.chunk_id: self.removed[p.chunk_id] for p in passages if p.chunk_id in self.removed
        }

    def with_variant(self, variant: Variant) -> "Policies":
        """Same index and embedder, other ranking. D3 compares the two on equal terms."""
        twin = object.__new__(Policies)
        twin.__dict__.update(self.__dict__, variant=variant)
        return twin

    def candidates(self, query: str, sku: str | None) -> list[Chunk]:
        """Fused candidates in base order. Both variants rank exactly this list."""
        scope = {sku} if sku else set(find_skus(query))
        query = ORDER_ID.sub(" ", query)  # Orders are never in the index.
        allowed = [i for i, c in enumerate(self.index) if in_scope(c.passage, scope)]
        tokens = tokenize(query)
        asked = set(find_concepts(query))
        # Sharing a common word such as "thời" is not evidence. A known concept is.
        lexical = {
            i: self.bm25.score(tokens, i)
            for i in allowed
            if asked & self.index[i].concepts or self.bm25.coverage(tokens, i) >= MIN_COVERAGE
        }
        rankings = [lexical]
        for embedder, vectors in zip(self.embedders, self.vectors):
            target = embedder.embed(query)
            near = dict.fromkeys(allowed, 0.0)
            for owner, vector in zip(self.owners, vectors):
                if owner in near:
                    near[owner] = max(near[owner], cosine(target, vector))
            rankings.append({i: s for i, s in near.items() if s >= embedder.floor})
        fused: Counter = Counter()
        for scores in rankings:
            top = sorted(scores, key=lambda i: (-scores[i], i))[:PER_INDEX]
            for rank, i in enumerate(top, 1):
                fused[i] += 1 / (RRF_K + rank)
        return [self.index[i] for i in sorted(fused, key=lambda i: (-fused[i], i))]

    def search_policy(self, query: str, sku: str | None) -> list[Passage]:
        found = self.candidates(query, sku)
        if self.variant == "rerank":
            ranked = self.reranker(query, sku, list(found))
            if Counter(c.passage for c in ranked) != Counter(c.passage for c in found):
                raise ValueError("Bước xếp hạng lại chỉ được đổi thứ tự ứng viên.")
            found = ranked
        return [c.passage for c in found[:TOP_K]]


@lru_cache(maxsize=1)
def default_policies() -> Policies:
    """Approved documents and their tags. Built without vectors because it only answers lookups."""
    return Policies(embedders=[])
