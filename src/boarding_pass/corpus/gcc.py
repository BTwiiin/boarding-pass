"""Stage 2 for General Conditions of Carriage: lines -> numbered sections.

Structure comes from the clause numbers printed at the start of a line ("17.2.2. ..."), not
from fonts. A numbered line opens a new section only if its number is a valid next number
after the previous clause (a first child, the next sibling, or the next sibling of an
ancestor). That guard stops wrapped lines that happen to start with a number from being taken
as clauses; every rejected candidate is reported.

Titles: a numbered line printed larger than body text is a heading; so is a short, title-like
numbered line ("15.6. Animals"), because some documents print subheadings at body size.

Special namespaces (see docs/corpus_build_log.md):
  front          text before clause 1 (cover page)
  def/<term>     one section per defined term in the definitions clause
  annex, annex.N the annex at the end, whose numbering restarts at 1
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from boarding_pass.corpus.pdf_lines import Line
from boarding_pass.corpus.sections import SectionDraft

NUM_RE = re.compile(r"^(\d{1,2}(?:\.\d{1,3}){0,5})\.\s+(\S.*)$")  # "17.2.2. In respect of..."
ANNEX_RE = re.compile(r"^annex\b", re.I)
DEFINITIONS_TITLE_RE = re.compile(r"definition", re.I)
DEF_TERM_RE = re.compile(r"^([A-Z][A-Z0-9 /&’'()\-]{0,60}[A-Z)]):\s")  # "APPLICABLE LAW: all laws..."
# A short numbered line that reads like a title: capitalised, no sentence punctuation, few words.
TITLE_LIKE_RE = re.compile(r"^[A-Z][^.;:,]{0,68}[^.;:,\s]$")
MAX_TITLE_WORDS = 10
# A clause reference inside text: at least one dot, not part of a longer number or a date.
REF_RE = re.compile(r"(?<![\d.,])(\d{1,2}(?:\.\d{1,3}){1,5})(?![\d,]|\.\d)")
HEADING_MARGIN = 1.0  # points above body size that make a line a heading


def is_valid_next(prev: tuple[int, ...] | None, cand: tuple[int, ...]) -> bool:
    """True if `cand` can follow clause `prev` (None = nothing seen yet in this namespace)."""
    if prev is None:
        return cand == (1,)
    if cand == prev + (1,):  # first child: 6.4 -> 6.4.1
        return True
    # next sibling at some level: 6.4.3 -> 6.4.4, 6.5 or 7
    return any(cand == prev[:k] + (prev[k] + 1,) for k in range(len(prev)))


def is_title_like(text: str) -> bool:
    return bool(TITLE_LIKE_RE.match(text)) and not text.isupper() and len(text.split()) <= MAX_TITLE_WORDS


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def join_lines(parts: list[str]) -> str:
    """Re-flow wrapped lines into a paragraph. Bullets start a new line."""
    out = ""
    for part in parts:
        if not out:
            out = part
        elif out.endswith("­"):  # soft hyphen at a line break: the word continues
            out = out[:-1] + part
        elif part.startswith("•"):
            out += "\n" + part
        elif re.search(r"[A-Za-z]-$", out) and part[:1].islower():  # "third-" + "party"
            out += part
        else:
            out += " " + part
    return out


@dataclass
class _Open:
    kind: str  # "front" | "clause" | "def" | "annex"
    path: str
    label: str = ""
    level: int = 0
    parent: str | None = None  # set when known at open time (definitions); else derived later
    title_parts: list[str] = field(default_factory=list)
    body_parts: list[str] = field(default_factory=list)
    pages: set[int] = field(default_factory=set)
    in_title: bool = False  # still collecting a heading that wraps over several lines
    title_from_shape: bool = False  # title inferred from a short line, not from font size

    def render(self) -> tuple[str, str]:
        title = " ".join(self.title_parts)
        body = join_lines(self.body_parts)
        if self.kind == "front":
            return "", "\n".join(self.body_parts)
        if self.kind == "def":
            return title, body  # body starts with "TERM: ..." exactly as printed
        if self.kind == "annex":
            return title, title + ("\n" + body if body else "")
        head = f"{self.label}." + (f" {title}" if title else "")
        if title:
            return title, head + ("\n" + body if body else "")
        return "", head + (" " + body if body else "")


def _parent_path(path: str, known: set[str]) -> str | None:
    """Nearest existing ancestor: 17.2.2 -> 17.2 (or 17 if 17.2 was never opened)."""
    if path in ("front", "annex"):
        return None
    namespace = "annex." if path.startswith("annex.") else ""
    parts = path[len(namespace) :].split(".")
    for k in range(len(parts) - 1, 0, -1):
        candidate = namespace + ".".join(parts[:k])
        if candidate in known:
            return candidate
    return "annex" if namespace else None


@dataclass
class GccParse:
    drafts: list[SectionDraft]
    warnings: list[str]  # numbering problems, for the report
    shape_titles: list[str]  # paths whose title was inferred from line shape


def parse_gcc(lines: list[Line], body_size: float) -> GccParse:
    warnings: list[str] = []
    opened: list[_Open] = [_Open(kind="front", path="front")]
    prev: tuple[int, ...] | None = None
    namespace = ""  # "" for the main clauses, "annex." after the annex heading
    top_clause: _Open | None = None  # the level-1 main clause we are in (to spot the definitions clause)

    for i, line in enumerate(lines):
        current = opened[-1]
        next_text = lines[i + 1].text if i + 1 < len(lines) else ""
        heading = line.size > body_size + HEADING_MARGIN

        if heading and namespace == "" and prev is not None and ANNEX_RE.match(line.text):
            namespace, prev, top_clause = "annex.", None, None
            annex = _Open(kind="annex", path="annex", level=1, title_parts=[line.text], in_title=True)
            annex.pages.add(line.page)
            opened.append(annex)
            continue

        match = NUM_RE.match(line.text)
        if match:
            cand = tuple(int(x) for x in match.group(1).split("."))
            skips_first = prev is not None and cand == prev + (2,)
            if is_valid_next(prev, cand) or skips_first:
                if skips_first:
                    warnings.append(
                        f"p{line.page}: '{match.group(1)}' accepted although the document skips "
                        f"{'.'.join(map(str, prev + (1,)))} (numbering as printed)"
                    )
                prev = cand
                rest = match.group(2)
                section = _Open(
                    kind="clause",
                    path=namespace + match.group(1),
                    label=match.group(1),
                    level=len(cand) + (1 if namespace else 0),
                )
                # A short line is only a title if the next line doesn't continue its sentence.
                if heading or (is_title_like(rest) and not next_text[:1].islower()):
                    section.title_parts.append(rest)
                    section.in_title = heading  # only font-size headings may wrap onto a 2nd line
                    section.title_from_shape = not heading
                else:
                    section.body_parts.append(rest)
                section.pages.add(line.page)
                opened.append(section)
                if len(cand) == 1 and namespace == "":
                    top_clause = section
                continue
            expected = ".".join(map(str, prev)) if prev else "start"
            warnings.append(
                f"p{line.page}: numbered line '{match.group(1)}' not taken as a clause "
                f"(not a valid next number after {namespace}{expected}); kept as text"
            )

        if heading and current.in_title and not current.body_parts:
            current.title_parts.append(line.text)  # a heading wrapping onto a second line
            current.pages.add(line.page)
            continue
        current.in_title = False

        # The definitions clause is recognised by its (possibly wrapped) title, e.g. "... / Definitions".
        in_definitions = top_clause is not None and DEFINITIONS_TITLE_RE.search(" ".join(top_clause.title_parts))
        term = DEF_TERM_RE.match(line.text) if in_definitions else None
        if term:
            definition = _Open(
                kind="def",
                path=f"def/{slugify(term.group(1))}",
                level=2,
                parent=top_clause.path,
                title_parts=[term.group(1)],
                body_parts=[line.text],
            )
            definition.pages.add(line.page)
            opened.append(definition)
            continue

        current.body_parts.append(line.text)
        current.pages.add(line.page)

    # De-duplicate definition slugs (two terms that slugify alike), with a warning.
    seen: dict[str, int] = {}
    for o in opened:
        if o.path in seen:
            seen[o.path] += 1
            warnings.append(f"duplicate path '{o.path}' renamed to '{o.path}-{seen[o.path]}'")
            o.path = f"{o.path}-{seen[o.path]}"
        else:
            seen[o.path] = 1

    known = {o.path for o in opened}
    drafts: list[SectionDraft] = []
    for o in opened:
        title, text = o.render()
        refs: list[str] = []
        if o.kind != "front":
            own_text = text[len(o.label) + 1 :] if o.label else text  # don't count its own number
            for ref in REF_RE.findall(own_text):
                if ref in known and ref != o.path and ref not in refs:
                    refs.append(ref)
        drafts.append(
            SectionDraft(
                path=o.path,
                parent_path=o.parent if o.parent else _parent_path(o.path, known),
                level=o.level,
                label=o.label,
                title=title,
                text=text,
                pages=sorted(o.pages),
                refs=refs,
            )
        )
    shape_titles = [o.path for o in opened if o.title_from_shape]
    return GccParse(drafts, warnings, shape_titles)
