"""Follow defined terms: a retrieved clause that uses a term its document defines brings the definition along.

The conditions of carriage and the subscription terms define their terms in sections `<doc>#def/<slug>` and
write them with capitals wherever they use them ("Total Fare"), so a capitalised match is enough. The
longest term wins: "Total Fare" does not also count as "Fare". A definition always comes from the same
document as the clause, and only one step is followed: terms used inside a definition are not looked up.
All defined terms are treated alike; none was picked by hand.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from boarding_pass.retrieval.chunks import Chunk, Section
from boarding_pass.retrieval.metrics import is_hit

SMALL_WORDS = {"of", "by", "for", "and", "the", "in", "on"}


def term_names(title: str) -> list[str]:
    """'DAY(S)' -> DAY; 'GOVERNMENT DECREE/DECREE' -> both; 'Subscriber or You' -> both."""
    return [name for part in re.split(r"/|\s+or\s+", re.sub(r"\s*\([^)]*\)", "", title)) if (name := part.strip())]


def _pattern(name: str) -> str:
    """The name with a capital at the start of every word but the small ones, in singular or plural."""
    def word(w: str) -> str:
        return f"(?i:{re.escape(w)})" if w.lower() in SMALL_WORDS else re.escape(w[0].upper()) + f"(?i:{re.escape(w[1:])})"

    return r"\s+".join(word(w) for w in name.split()) + "(?:s|es|S|ES)?"


class DefinedTerms:
    def __init__(self, sections: dict[str, list[Section]], chunks: Sequence[Chunk]):
        """For every document with definitions: a search pattern and the chunk that holds each definition."""
        self.docs: dict[str, tuple[re.Pattern[str], list[Chunk]]] = {}
        for doc_id, doc in sections.items():
            in_doc = [c for c in chunks if c.doc_id == doc_id]
            found = []
            for s in doc:
                if "#def/" in s.section_id:
                    home = next((c for c in in_doc if is_hit(c, s.section_id)), None)
                    if home is not None:
                        found += [(name, home) for name in term_names(s.title)]
            if found:
                found.sort(key=lambda f: -len(f[0]))  # longest first
                groups = "|".join(f"({_pattern(name)})" for name, _ in found)
                self.docs[doc_id] = re.compile(rf"(?<!\w)(?:{groups})(?!\w)"), [home for _, home in found]

    def used_in(self, chunk: Chunk) -> list[Chunk]:
        """The definitions of the terms the chunk uses, in order of first use."""
        if chunk.doc_id not in self.docs or any("#def/" in s.section_id for s in chunk.spans):
            return []
        pattern, homes = self.docs[chunk.doc_id]
        return list({homes[m.lastindex - 1].chunk_id: homes[m.lastindex - 1]
                     for m in pattern.finditer(chunk.body)}.values())

    def follow(self, ranked: Sequence[Chunk]) -> list[Chunk]:
        """Every chunk followed by the definitions it needs, each chunk only once."""
        out: dict[str, Chunk] = {}
        for chunk in ranked:
            for c in (chunk, *self.used_in(chunk)):
                out.setdefault(c.chunk_id, c)
        return list(out.values())
