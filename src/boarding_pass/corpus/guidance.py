"""Stage 2 for the Commission's interpretative guidelines (doc_type `guidance`): lines -> sections.

Layout of the Official Journal C-series notice (one column):
  page 1        masthead and title                      -> `front`
  pages 1-3     "TABLE OF CONTENTS" up to the first heading -> dropped (counted in the report)
  headings      "2. SCOPE ..." / "2.1. Territorial scope" (bold), "2.1.2. Concept of ..." (italic,
                not detected: recognised by its number), "A. General" ... "G." (bold parts of a
                level-2 heading; in this notice only 4.4 has them)
  body          paragraphs; lists printed as "—", "(a)", "a)", "(1)" items with a hanging indent
  footnotes     "(76) Case C-..." in a smaller font at the bottom of the page

A number opens a heading only if it is the valid next number (after 2.1.5: 2.1.6, 2.2 or 3), so
a sentence that starts with a number stays text. A heading may wrap: the next lines belong to it
while they are close below it and either bold (bold headings) or indented past the margin.

Section paths (doc_id prefix omitted): front, 1, 2.1, 2.1.2, 4.4.b (part B of 4.4; 4.4.1-4.4.3
hang under it), fn76. Citations: "Section 2.1.2", "Section 4.4 B", "Footnote 76".

References: "Section 5.3" / "Sections 4.2 and 4.3" / "Section E" (a part of 4.4) inside this
document, and footnote markers. A marker is printed like any "(n)" in the text ("Article 5(3)"),
so "(n)" counts as a marker only when n is the next footnote number not yet seen in reading order.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from boarding_pass.corpus.law import BULLETS, SMALL, hyphenated_compounds, join_text
from boarding_pass.corpus.pdf_lines import Line
from boarding_pass.corpus.sections import SectionDraft

TOC_RE = re.compile(r"^TABLE OF CONTENTS$")
NUMBERED_RE = re.compile(r"^(\d{1,2}(?:\.\d{1,2}){0,2})\.\s+(\S.*)$")
LETTERED_RE = re.compile(r"^([A-Z])\.\s+(\S.*)$")
FOOTNOTE_RE = re.compile(r"^\((\d{1,3})\)\s+\S")
MARKER_RE = re.compile(r"\((\d{1,3})\)")
# A new list item or paragraph label at the start of a line: "— ", "(a) ", "a) ", "(1) ", "(iv) ".
ITEM_RE = re.compile(r"^(?:[—–•]\s|\(?[a-z]{1,4}\)\s|\(\d{1,2}\)\s)")
SECTION_REF_RE = re.compile(r"\bSections?\s+((?:(?:\d{1,2}(?:\.\d{1,2}){0,2}|[A-G])\b(?:,\s*|\s+(?:and|or|to)\s+)?)+)")
SECTION_ITEM_RE = re.compile(r"\d{1,2}(?:\.\d{1,2}){0,2}|[A-G]")

MARGIN_TOLERANCE = 2.0  # pt
WRAP_GAP = 14.0  # pt from one line's top to the next: more than one line of body text = a new block


@dataclass
class _Section:
    path: str
    parent: str | None
    level: int
    label: str
    head: list[str]  # heading lines as printed
    body: list[str] = field(default_factory=list)  # parts for join_text; "\n..." starts a new block
    pages: set[int] = field(default_factory=set)
    bold: bool = False


@dataclass
class GuidanceParse:
    drafts: list[SectionDraft]
    warnings: list[str]
    source_chars: int  # non-space characters of the lines read (table of contents excluded)
    toc_lines: int
    toc_chars: int
    footnote_markers: int  # markers matched to a footnote


def _next_numbers(last: list[int]) -> list[list[int]]:
    """Valid numbers after `last` (e.g. [2, 1, 5] -> [2, 1, 6], [2, 1, 5, 1]?, [2, 2], [3]):
    the next sibling at each level, or a first child one level down (max three levels)."""
    out = [last[:k] + [last[k] + 1] for k in range(len(last))]
    if len(last) < 3:
        out.append(last + [1])
    return out


def parse_guidance(lines: list[Line], body_size: float) -> GuidanceParse:
    warnings: list[str] = []
    margin = min((l.x0 for l in lines if abs(l.size - body_size) < 0.3), default=0.0)
    sections: dict[str, _Section] = {}
    order: list[str] = []

    def open_(path: str, parent: str | None, level: int, label: str, head: list[str], bold: bool = False) -> _Section:
        if path in sections:
            raise ValueError(f"guidance: section '{path}' opened twice")
        s = _Section(path, parent, level, label, head, bold=bold)
        sections[path] = s
        order.append(path)
        return s

    front = open_("front", None, 0, "", [])
    current = front
    phase = "front"  # front -> toc -> body
    number: list[int] = []  # last numbered heading, e.g. [4, 4, 7]
    letter = ""  # last lettered part inside 4.4
    note: _Section | None = None
    next_fn = 1
    fn_refs: dict[str, list[str]] = {}
    toc_lines = toc_chars = 0
    prev: Line | None = None
    in_heading = False  # the previous line was (part of) a heading: wrapped lines may follow

    def scan_markers(text: str, path: str) -> None:
        nonlocal next_fn
        for n in MARKER_RE.findall(text):
            if int(n) == next_fn:
                fn_refs.setdefault(path, []).append(f"fn{n}")
                next_fn += 1

    for line in lines:
        text = line.text
        small = line.size < SMALL * body_size

        if phase == "front":
            if TOC_RE.match(text):
                phase = "toc"
                toc_lines, toc_chars = 1, len(re.sub(r"\s+", "", text))
            else:
                front.head.append(text)
                front.pages.add(line.page)
            continue
        if phase == "toc":
            m = NUMBERED_RE.match(text)
            if not (line.bold and m and m.group(1) == "1"):
                toc_lines += 1
                toc_chars += len(re.sub(r"\s+", "", text))
                continue
            phase = "body"

        # --- footnotes: their own sections, so they never split a sentence of the text ---
        if small and (m := FOOTNOTE_RE.match(text)):
            path = f"fn{m.group(1)}"
            note = open_(path, None, 1, f"({m.group(1)})", [])
            note.body.append(text)
            note.pages.add(line.page)
            continue
        if small and note is not None:
            note.body.append(text)  # a footnote's wrapped line (also when it runs onto the next page)
            note.pages.add(line.page)
            continue
        if small:
            warnings.append(f"p{line.page}: small line outside a footnote kept as text: {text[:50]!r}")

        # --- headings ---
        at_margin = abs(line.x0 - margin) <= MARGIN_TOLERANCE
        m = NUMBERED_RE.match(text)
        nums = [int(x) for x in m.group(1).split(".")] if m else []
        if m and nums in _next_numbers(number) and (line.bold or (len(nums) == 3 and at_margin)):
            number, letter = nums, ("" if len(nums) <= 2 else letter)
            path = ".".join(map(str, nums))
            parent = ".".join(map(str, nums[:-1])) or None
            if len(nums) == 3 and letter:
                parent = f"{parent}.{letter.lower()}"  # 4.4.1 hangs under part B of 4.4
            level = sections[parent].level + 1 if parent else 1
            current = open_(path, parent, level, m.group(1), [text], bold=line.bold)
            scan_markers(text, path)
            in_heading, prev = True, line
            continue
        m = LETTERED_RE.match(text)
        if (m and line.bold and len(number) >= 2
                and m.group(1) == (chr(ord(letter) + 1) if letter else "A")):
            letter = m.group(1)  # the number sequence goes on: 4.4.3, C., 4.4.4
            owner = ".".join(map(str, number[:2]))
            current = open_(f"{owner}.{letter.lower()}", owner, sections[owner].level + 1, letter, [text], bold=True)
            scan_markers(text, current.path)
            in_heading, prev = True, line
            continue
        close = prev is not None and line.page == prev.page and line.top - prev.top <= WRAP_GAP
        if in_heading and close and (line.bold if current.bold else line.x0 > margin + 20):
            current.head.append(text)  # a wrapped heading
            scan_markers(text, current.path)
            prev = line
            continue
        in_heading = False

        # --- body text ---
        scan_markers(text, current.path)
        new_block = (
            not current.body
            or ITEM_RE.match(text) is not None
            or (prev is not None and line.page == prev.page and line.top - prev.top > WRAP_GAP)
            or (prev is not None and line.page != prev.page and current.body[-1].rstrip().endswith((".", ":", ";")))
        )
        current.body.append(("\n" if new_block else "") + text)
        current.pages.add(line.page)
        prev = line

    # --- checks ---
    footnotes = sorted(int(p[2:]) for p in order if p.startswith("fn"))
    if footnotes != list(range(1, len(footnotes) + 1)):
        warnings.append(f"footnote numbers are not 1..{len(footnotes)} in order")
    if next_fn - 1 != len(footnotes):
        warnings.append(f"footnote markers matched: {next_fn - 1} of {len(footnotes)} (first unmatched: ({next_fn}))")
    if phase != "body":
        raise ValueError("guidance: no '1.' heading after the table of contents")

    # --- drafts ---
    compounds = frozenset(hyphenated_compounds(lines))
    known = set(order)
    drafts: list[SectionDraft] = []
    for path in order:
        s = sections[path]
        title = _title(s)
        if path == "front":
            text = "\n".join(s.head)
        elif path.startswith("fn"):
            text = join_text(s.body, compounds=compounds)
        else:
            body = join_text(s.body, compounds=compounds)
            text = "\n".join(p for p in (join_text(s.head, compounds=compounds), body) if p)
        drafts.append(SectionDraft(
            path=path, parent_path=s.parent, level=s.level, label=s.label, title=title, text=text,
            pages=sorted(s.pages), citation=citation(path),
            refs=_section_refs(text, path, known) + fn_refs.get(path, []),
        ))
    source_chars = sum(len(re.sub(r"\s+", "", l.text)) for l in lines) - toc_chars
    return GuidanceParse(drafts, warnings, source_chars, toc_lines, toc_chars, next_fn - 1)


def _title(s: _Section) -> str:
    if s.path == "front" or s.path.startswith("fn") or not s.head:
        return ""
    head = " ".join(s.head)
    return re.sub(r"^(?:\d{1,2}(?:\.\d{1,2}){0,2}|[A-Z])\.\s+", "", head)


def citation(path: str) -> str:
    """front -> "Title", 2.1.2 -> "Section 2.1.2", 4.4.b -> "Section 4.4 B", fn76 -> "Footnote 76"."""
    if path == "front":
        return "Title"
    if m := re.match(r"^fn(\d+)$", path):
        return f"Footnote {m.group(1)}"
    if m := re.match(r"^(\d+\.\d+)\.([a-z])$", path):
        return f"Section {m.group(1)} {m.group(2).upper()}"
    if re.match(r"^\d{1,2}(?:\.\d{1,2}){0,2}$", path):
        return f"Section {path}"
    raise ValueError(f"no citation rule for guidance path '{path}'")


def _section_refs(text: str, own_path: str, known: set[str]) -> list[str]:
    """"Section 5.3", "Sections 4.2 and 4.3", "Section E" (a lettered part; resolved only if one
    part in the document has that letter) -> existing paths."""
    refs: list[str] = []
    for m in SECTION_REF_RE.finditer(text):
        for item in SECTION_ITEM_RE.findall(m.group(1)):
            if item.isalpha():
                parts = [p for p in known if p.endswith("." + item.lower())]
                path = parts[0] if len(parts) == 1 else ""
            else:
                path = item
            if path in known and path != own_path and path not in refs:
                refs.append(path)
    return refs
