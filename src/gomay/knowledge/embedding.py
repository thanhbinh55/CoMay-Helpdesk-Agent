"""Vector side of hybrid search.

`ConceptVectors` always runs: offline, deterministic and free of extra packages, but blind to wording
outside its vocabulary. `FastEmbedder` adds a multilingual sentence model on the CPU through ONNX.
Choose it with `EMBEDDING_MODEL_ID`, so the manifest names every model behind a result. Neither
class sends a customer question over the network.
"""

import math
import os
from collections import Counter
from collections.abc import Sequence
from typing import Protocol

from .concepts import find_concepts
from .text import folded_words

DEFAULT_SENTENCE_MODEL = "intfloat/multilingual-e5-large"

# A vector is a sparse or dense mapping from feature to weight, already at unit length.
Vector = dict


class Embedder(Protocol):
    model_id: str
    floor: float  # Below this cosine a passage is not evidence for the query.

    def fit(self, documents: Sequence[str]) -> list[Vector]: ...

    def embed(self, query: str) -> Vector: ...


def unit(vector: Vector) -> Vector:
    length = math.sqrt(sum(v * v for v in vector.values()))
    return {k: v / length for k, v in vector.items()} if length else {}


def cosine(a: Vector, b: Vector) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(weight * b.get(key, 0.0) for key, weight in a.items())


class ConceptVectors:
    """TF-IDF over store concepts and character trigrams. Trigrams absorb typos."""

    model_id = "gomay-concepts-v1"
    floor = 0.2
    concept_weight = 4.0

    def __init__(self):
        self.idf: dict[str, float] = {}

    def _features(self, text: str) -> Counter:
        features: Counter = Counter()
        for word in folded_words(text):
            padded = f"_{word}_"
            for i in range(len(padded) - 2):
                features[padded[i : i + 3]] += 1
        for concept in find_concepts(text):
            features[f"concept:{concept}"] += self.concept_weight
        return features

    def fit(self, documents: Sequence[str]) -> list[Vector]:
        rows = [self._features(d) for d in documents]
        seen = Counter(key for row in rows for key in row)
        self.idf = {k: math.log((len(rows) + 1) / (n + 0.5)) for k, n in seen.items()}
        return [self._weigh(row) for row in rows]

    def embed(self, query: str) -> Vector:
        return self._weigh(self._features(query))

    def _weigh(self, row: Counter) -> Vector:
        # Features unseen in the corpus still lengthen the vector, so foreign topics score low.
        unseen = math.log(2 * (len(self.idf) + 1)) if self.idf else 1.0
        unseen = min(unseen, max(self.idf.values(), default=1.0))
        return unit({k: n * self.idf.get(k, unseen) for k, n in row.items()})


class FastEmbedder:
    """Sentence embeddings from the optional `fastembed` package."""

    # Cosines of off-topic questions, measured on tests/knowledge/retrieval_dev.json. E5 scores
    # unrelated text near 0.8, so one threshold cannot serve every model.
    floors = {"intfloat/multilingual-e5-large": 0.82}

    def __init__(self, model_id: str = DEFAULT_SENTENCE_MODEL):
        try:
            from fastembed import TextEmbedding
        except ImportError as err:
            raise RuntimeError(
                "EMBEDDING_MODEL_ID cần gói fastembed. Chạy bằng `uv run --with fastembed ...` "
                "hoặc bỏ trống biến này để dùng bộ vector cục bộ."
            ) from err
        self.model_id = model_id
        self.floor = self.floors.get(model_id, 0.45)
        self.model = TextEmbedding(model_id)

    def fit(self, documents: Sequence[str]) -> list[Vector]:
        return [_dense(row) for row in self.model.passage_embed(list(documents))]

    def embed(self, query: str) -> Vector:
        return _dense(next(iter(self.model.query_embed(query))))


def _dense(row) -> Vector:
    return unit(dict(enumerate(map(float, row))))


def embedders_from_env() -> list[Embedder]:
    """Concept vectors always run. A sentence model joins them when one is configured."""
    model_id = os.environ.get("EMBEDDING_MODEL_ID", "").strip()
    spaces: list[Embedder] = [ConceptVectors()]
    if model_id and model_id != ConceptVectors.model_id:
        spaces.append(FastEmbedder(model_id))
    return spaces
