"""Load markdown runbooks and find the ones most relevant to an alert.

Plain TF-IDF over words; no vector DB needed for a few dozen runbooks.
"""

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

WORD = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    # split CamelCase alert names: HighErrorRate -> high error rate
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    return WORD.findall(text.lower())


@dataclass
class Runbook:
    name: str
    title: str
    text: str


class RunbookIndex:
    def __init__(self, runbooks: list[Runbook]):
        self.runbooks = runbooks
        self.docs = [Counter(tokenize(r.name + " " + r.title + " " + r.text)) for r in runbooks]
        n = len(runbooks)
        df = Counter(t for d in self.docs for t in d)
        self.idf = {t: math.log((n + 1) / (c + 1)) + 1 for t, c in df.items()}

    @classmethod
    def from_dir(cls, path: str | Path) -> "RunbookIndex":
        books = []
        for f in sorted(Path(path).glob("*.md")):
            text = f.read_text(encoding="utf-8")
            first = text.strip().splitlines()[0] if text.strip() else f.stem
            books.append(Runbook(name=f.stem, title=first.lstrip("# ").strip(), text=text))
        return cls(books)

    def search(self, query: str, k: int = 2, min_score: float = 0.05) -> list[tuple[Runbook, float]]:
        q = Counter(tokenize(query))
        if not q or not self.runbooks:
            return []
        scored = []
        for book, doc in zip(self.runbooks, self.docs, strict=True):
            total = sum(doc.values()) or 1
            score = sum(
                (doc[t] / total) * self.idf.get(t, 0) * qc for t, qc in q.items() if t in doc
            )
            # an exact alert-name match in the title is a strong signal
            if any(t in tokenize(book.title) for t in q):
                score *= 2
            scored.append((book, score))
        scored.sort(key=lambda x: x[1], reverse=True)
        return [(b, round(s, 4)) for b, s in scored[:k] if s >= min_score]
