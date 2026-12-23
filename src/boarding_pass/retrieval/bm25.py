"""BM25: rank chunks by the words they share with the query. No model, nothing to train.

A chunk's score is the sum, over the query's words, of
    idf(word) * tf * (k1 + 1) / (tf + k1 * (1 - b + b * length / average length))
- idf: a word that few chunks contain counts more than a common one.
- tf, how often the word is in the chunk: repeats help less and less (k1 sets how fast).
- length: a long chunk has more words by chance, so its counts are discounted (b sets how much).

k1 = 1.5 and b = 0.75 are the usual defaults and are not tuned on dev. Words are lower-cased and compared
exactly: "cancel" does not match "cancelled".
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable, Sequence

from boarding_pass.retrieval.chunks import Chunk

_WORD_RE = re.compile(r"\w+")


def words(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


class BM25Index:
    def __init__(self, chunks: Sequence[Chunk], *, k1: float = 1.5, b: float = 0.75):
        self.chunks = list(chunks)
        self.k1, self.b = k1, b
        self.counts = [Counter(words(c.text)) for c in self.chunks]
        self.lengths = [sum(c.values()) for c in self.counts]
        self.average = sum(self.lengths) / len(self.lengths) if self.lengths else 0.0
        df = Counter(w for c in self.counts for w in c)
        n = len(self.chunks)
        self.idf = {w: math.log(1 + (n - d + 0.5) / (d + 0.5)) for w, d in df.items()}

    def score(self, query_words: Sequence[str], i: int) -> float:
        counts, total = self.counts[i], 0.0
        norm = self.k1 * (1 - self.b + self.b * self.lengths[i] / self.average)
        for w in query_words:
            tf = counts.get(w, 0)
            if tf:
                total += self.idf[w] * tf * (self.k1 + 1) / (tf + norm)
        return total

    def search(self, query: str, k: int = 10, keep: Callable[[Chunk], bool] | None = None) -> list[tuple[Chunk, float]]:
        """The k best chunks with their scores, best first. Chunks that share no word with the query are
        never returned; ties keep the corpus order. `keep` leaves out chunks before ranking."""
        query_words = words(query)
        scored = [(self.score(query_words, i), i) for i, c in enumerate(self.chunks) if keep is None or keep(c)]
        best = sorted((x for x in scored if x[0] > 0), key=lambda x: (-x[0], x[1]))[:k]
        return [(self.chunks[i], s) for s, i in best]
