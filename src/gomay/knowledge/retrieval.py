from pathlib import Path

from gomay.contracts.knowledge import Passage


class Policies:
    """Small lexical baseline. B2 owns ranking, filters and evaluation."""

    def __init__(self, directory: Path):
        self.chunks = []
        for file in sorted(directory.glob("*.md")):
            for section in file.read_text(encoding="utf-8").split("\n## ")[1:]:
                key, content = section.strip().split("\n", 1)
                self.chunks.append(
                    Passage(
                        chunk_id=key,
                        content=content,
                        version="v1",
                        sku={"faq#1": "KB75", "tuong-thich#1": "KB68"}.get(key),
                    )
                )

    def search_policy(self, query: str, sku: str | None) -> list[Passage]:
        # TODO(B2): index metadata for each SKU. B3 adds the rerank variant.
        tokens = set(query.casefold().split())

        def score(p: Passage) -> int:
            return len(tokens.intersection(p.content.casefold().split()))

        matches = [p for p in self.chunks if p.sku in (sku, None) and score(p)]
        return sorted(matches, key=score, reverse=True)[:3]
