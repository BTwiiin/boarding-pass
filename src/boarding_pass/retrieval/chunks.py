"""Two ways to cut the corpus into chunks. Both record which sections each chunk contains.

A. `fixed_chunks`: windows of 350 tokens with 50 tokens of overlap, ignoring the structure.
B. `structure_chunks`: one numbered rule with its sub-points per chunk.
   1. A section that is only a heading is not a chunk; its title goes into the header line of the
      chunks below it. A rule is the topmost section under the headings that has text of its own.
   2. A rule over 400 tokens (header included) is split at its sub-points, and the rule's
      introduction is repeated in every part. A long section without sub-points is split at line
      breaks, then at sentences, then at a fixed size.
   3. A rule under 40 tokens is merged with the next rule under the same heading (the last one with
      the rule before it), if the result still fits.

Both start every chunk with the same kind of header line, so only the boundaries differ:
[document · headings above the first section · its citation]. The support policy and the fee sheet are
left out: they are always in the prompt.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from functools import cached_property
from pathlib import Path

import duckdb

from boarding_pass.env.layout import REPO_ROOT

SECTIONS_PATH = REPO_ROOT / "data" / "private" / "sections.parquet"
CHUNKS_DIR = REPO_ROOT / "data" / "private" / "chunks"
ALWAYS_IN_PROMPT = ("fees", "support-policy")

FIXED_SIZE, FIXED_OVERLAP = 350, 50
MAX_TOKENS, MIN_TOKENS = 400, 40

DOC_LABELS = {  # neutral names; the headers never name the airline
    "gcc-hu": "Conditions of carriage, company hu", "gcc-uk": "Conditions of carriage, company uk",
    "gcc-mt": "Conditions of carriage, company mt", "gcc-page": "Web page on the conditions of carriage",
    "help-adding-baggage": "Help page, adding baggage", "help-checked-baggage": "Help page, checked baggage",
    "subscription-terms": "Subscription terms", "eu261": "Regulation EU261", "uk261": "Regulation UK261",
    "eu261-guidelines": "Commission guidelines on EU261", "reg2027": "Regulation 2027/97 on air carrier liability",
    "montreal": "Montreal Convention",
}

TokenSpans = Callable[[str], list[tuple[int, int]]]  # text -> (start, end) characters of each token


@dataclass(frozen=True)
class Section:
    section_id: str
    doc_id: str
    company: str
    parent_id: str | None
    label: str
    citation: str
    title: str
    text: str


@dataclass(frozen=True)
class Span:
    """The part of one section that is in a chunk: characters start..end of the section's text."""
    section_id: str
    start: int
    end: int
    section_chars: int  # length of the whole section
    section_fits: bool  # False: the section is too long for one chunk of this strategy

    @property
    def chars(self) -> int:
        return self.end - self.start

    @property
    def whole(self) -> bool:
        return self.start == 0 and self.end == self.section_chars


@dataclass
class Chunk:
    chunk_id: str
    doc_id: str
    company: str
    header: str
    body: str
    n_tokens: int  # header and body
    spans: list[Span] = field(default_factory=list)

    @property
    def text(self) -> str:
        """What is searched and what the model will see."""
        return f"{self.header}\n{self.body}"


# --- tokens and sections --------------------------------------------------------------------------------

def load_token_spans(path: Path | None = None) -> TokenSpans:
    """The local agent model's own tokenizer (read from disk, nothing is downloaded).
    Needs tokenizers 0.x: version 1.0 has no character offsets yet."""
    from tokenizers import Tokenizer

    if path is None:
        home = Path(os.environ.get("HF_HOME", "~/llm-models/huggingface")).expanduser()
        found = sorted(home.glob("hub/models--mlx-community--Qwen3.6-35B-A3B-4bit/snapshots/*/tokenizer.json"))
        if not found:
            raise FileNotFoundError(f"no tokenizer.json of the agent model under {home}")
        path = found[-1]
    tokenizer = Tokenizer.from_file(str(path))
    return lambda text: tokenizer.encode(text, add_special_tokens=False).offsets


def load_sections(path: Path = SECTIONS_PATH) -> dict[str, list[Section]]:
    """The searchable documents' sections in reading order, per document."""
    rows = duckdb.connect().execute(
        "SELECT section_id, doc_id, company, parent_id, coalesce(label, ''), coalesce(citation, ''), "
        "coalesce(title, ''), text FROM read_parquet(?) ORDER BY doc_id, ord", [str(path)]).fetchall()
    docs: dict[str, list[Section]] = {}
    for row in rows:
        if row[1] not in ALWAYS_IN_PROMPT:
            docs.setdefault(row[1], []).append(Section(*row))
    return docs


def _letters(text: str) -> str:
    return re.sub(r"\W+", "", text).lower()


class _Doc:
    """One document's sections with the lookups both strategies need."""

    def __init__(self, sections: list[Section], token_spans: TokenSpans):
        self.sections = sections
        self.token_spans = token_spans
        self.by_id = {s.section_id: s for s in sections}
        self.children: dict[str | None, list[Section]] = {}
        for s in sections:
            self.children.setdefault(s.parent_id, []).append(s)
        self.doc_id, self.company = sections[0].doc_id, sections[0].company

    def count(self, text: str) -> int:
        return len(self.token_spans(text))

    def is_heading(self, s: Section) -> bool:
        """Only a label and a title, with sections below it."""
        return (s.section_id in self.children and bool(s.title)
                and _letters(s.text) in (_letters(s.label + s.title), _letters(s.title)))

    def header(self, first: Section) -> str:
        parts, node = [], first
        while node is not None:
            name = node.citation
            if node.title and _letters(node.title) not in _letters(node.citation):
                name = f"{name} {node.title}".strip()
            parts.append(name)
            node = self.by_id.get(node.parent_id) if node.parent_id else None
        return "[" + " · ".join([DOC_LABELS.get(self.doc_id, self.doc_id), *filter(None, reversed(parts))]) + "]"


# --- A: fixed size ----------------------------------------------------------------------------------------

def fixed_chunks(sections: list[Section], token_spans: TokenSpans, *, size: int = FIXED_SIZE,
                 overlap: int = FIXED_OVERLAP) -> list[Chunk]:
    doc = _Doc(sections, token_spans)
    starts, pos = [], 0
    for s in sections:
        starts.append(pos)
        pos += len(s.text) + 2
    text = "\n\n".join(s.text for s in sections)
    fits = {s.section_id: doc.count(s.text) <= size for s in sections}
    tokens = token_spans(text)
    chunks = []
    for i in range(0, len(tokens), size - overlap):
        window = tokens[i:i + size]
        lo, hi = window[0][0], window[-1][1]
        spans = []
        for s, at in zip(sections, starts, strict=True):
            a, b = max(lo, at), min(hi, at + len(s.text))
            if a < b:
                spans.append(Span(s.section_id, a - at, b - at, len(s.text), fits[s.section_id]))
        if spans:
            header, body = doc.header(doc.by_id[spans[0].section_id]), text[lo:hi].strip()
            chunks.append(Chunk(f"fixed:{doc.doc_id}:{len(chunks) + 1:04d}", doc.doc_id, doc.company, header, body,
                                doc.count(f"{header}\n{body}"), spans))
        if i + size >= len(tokens):
            break
    return chunks


# --- B: by structure --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class _Piece:
    """Characters start..end of one section."""
    section: Section
    start: int
    end: int

    @cached_property
    def text(self) -> str:
        return self.section.text[self.start:self.end].strip()


def _whole(s: Section) -> _Piece:
    return _Piece(s, 0, len(s.text))


def _split_points(text: str, pattern: str) -> list[tuple[int, int]]:
    cuts = [0, *(m.end() for m in re.finditer(pattern, text)), len(text)]
    return [(a, b) for a, b in zip(cuts, cuts[1:], strict=False) if text[a:b].strip()]


class _Structure:
    def __init__(self, doc: _Doc, max_tokens: int, min_tokens: int):
        self.doc, self.max, self.min = doc, max_tokens, min_tokens

    def size(self, pieces: list[_Piece]) -> int:
        return self.doc.count(self.doc.header(pieces[0].section) + "\n" + "\n".join(p.text for p in pieces))

    def body_size(self, pieces: list[_Piece]) -> int:
        return self.doc.count("\n".join(p.text for p in pieces))

    def subtree(self, s: Section) -> list[_Piece]:
        return [_whole(s), *(p for c in self.doc.children.get(s.section_id, []) for p in self.subtree(c))]

    def pack(self, items: list[list[_Piece]], intro: list[_Piece]) -> list[list[_Piece]]:
        """Fill parts with as many whole items as fit, each part starting with the introduction."""
        parts: list[list[_Piece]] = []
        current: list[_Piece] = []
        for item in items:
            if current and self.size(intro + current + item) > self.max:
                parts.append(intro + current)
                current = []
            current = current + item
        return [*parts, intro + current] if current else parts

    def split_text(self, s: Section) -> list[list[_Piece]]:
        """A long section without sub-points: line breaks, then sentences, then a fixed size."""
        def cut(a: int, b: int, patterns: list[str]) -> list[_Piece]:
            piece = _Piece(s, a, b)
            if self.size([piece]) <= self.max:
                return [piece]
            if patterns:
                points = _split_points(s.text[a:b], patterns[0])
                return [q for x, y in points for q in cut(a + x, a + y, patterns[1:])]
            tokens = self.doc.token_spans(s.text[a:b])
            step = max(1, self.max - self.doc.count(self.doc.header(s)) - 10)
            groups = [tokens[i:i + step] for i in range(0, len(tokens), step)]
            return [_Piece(s, a + g[0][0], a + g[-1][1]) for g in groups]

        packed = self.pack([[p] for p in cut(0, len(s.text), [r"\n+", r"(?<=[.;:?!])\s+"])], [])
        return [[_Piece(s, part[0].start, part[-1].end)] for part in packed]  # neighbours: one piece again

    def split(self, s: Section, above: list[_Piece]) -> list[list[_Piece]]:
        """Parts of at most `max` tokens. `above`: introductions of the rules this one is nested in."""
        everything = above + self.subtree(s)
        if self.size(everything) <= self.max:
            return [everything]
        children = self.doc.children.get(s.section_id, [])
        if not children:
            return [above + self.subtree(s)] if self.size(above + [_whole(s)]) <= self.max else self.split_text(s)
        intro, parts = above + [_whole(s)], []
        if self.size(intro) > self.max // 2:  # too long to repeat: it becomes its own part(s)
            parts, intro = self.split_text(s), []
        run: list[list[_Piece]] = []
        for child in children:
            tree = self.subtree(child)
            if self.size(intro + tree) <= self.max:
                run.append(tree)
                continue
            parts += self.pack(run, intro) + self.split(child, intro)
            run = []
        return parts + self.pack(run, intro)

    def chunks_below(self, parent: str | None) -> list[list[_Piece]]:
        out: list[list[_Piece]] = []
        run: list[list[_Piece]] = []  # rules in a row under the same heading

        def flush() -> None:
            out.extend(self.merge_small(run))
            run.clear()

        siblings = self.doc.children.get(parent, [])
        notes = [s for s in siblings if "#fn" in s.section_id]  # footnotes stand between other sections
        for s in (x for x in siblings if x not in notes):
            if self.doc.is_heading(s):
                flush()
                out += self.chunks_below(s.section_id)
            else:
                run += self.split(s, [])
        flush()
        run += [part for s in notes for part in self.split(s, [])]
        flush()
        return out

    def merge_small(self, units: list[list[_Piece]]) -> list[list[_Piece]]:
        merged: list[list[_Piece]] = []
        for unit in units:
            if merged and self.body_size(merged[-1]) < self.min and self.size(merged[-1] + unit) <= self.max:
                merged[-1] = merged[-1] + unit
            else:
                merged.append(unit)
        if len(merged) > 1 and self.body_size(merged[-1]) < self.min and self.size(merged[-2] + merged[-1]) <= self.max:
            last = merged.pop()
            merged[-1] = merged[-1] + last
        return merged


def structure_chunks(sections: list[Section], token_spans: TokenSpans, *, max_tokens: int = MAX_TOKENS,
                     min_tokens: int = MIN_TOKENS) -> list[Chunk]:
    doc = _Doc(sections, token_spans)
    build = _Structure(doc, max_tokens, min_tokens)
    order = {s.section_id: i for i, s in enumerate(sections)}
    units = sorted(build.chunks_below(None), key=lambda u: (order[u[-1].section.section_id], u[-1].start))
    chunks = []
    for unit in units:
        header, body = doc.header(unit[0].section), "\n".join(p.text for p in unit)
        spans = [Span(p.section.section_id, p.start, p.end, len(p.section.text),
                      build.size([_whole(p.section)]) <= max_tokens) for p in unit]
        chunks.append(Chunk(f"structure:{doc.doc_id}:{len(chunks) + 1:04d}", doc.doc_id, doc.company, header, body,
                            build.size(unit), spans))
    return chunks


# --- files --------------------------------------------------------------------------------------------------

STRATEGIES = {"fixed": fixed_chunks, "structure": structure_chunks}


def build_chunks(strategy: str, token_spans: TokenSpans, sections_path: Path = SECTIONS_PATH) -> list[Chunk]:
    return [c for sections in load_sections(sections_path).values() for c in STRATEGIES[strategy](sections, token_spans)]


def write_chunks(chunks: Iterable[Chunk], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(asdict(c), ensure_ascii=False) + "\n" for c in chunks), encoding="utf-8")


def read_chunks(strategy: str, chunks_dir: Path = CHUNKS_DIR) -> list[Chunk]:
    path = chunks_dir / f"{strategy}.jsonl"
    if not path.exists():
        raise FileNotFoundError(f"{path} not found: run `boarding-pass retrieval build`")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return [Chunk(**{**r, "spans": [Span(**s) for s in r["spans"]]}) for r in rows]
