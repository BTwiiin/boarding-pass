"""Stage 2 for legal texts (EU261, UK261, Regulation 2027/97, Montreal Convention): lines -> sections.

Structure comes from the headings and numbers printed at the start of a line:
  "Article 7" / "CHAPTER III"            articles and chapters (a title may follow on its own line)
  "1." (EUR-Lex) or "1" (legislation.gov.uk)   paragraphs
  "(a)" (EUR-Lex) or an indented "a" (UK)      points; "(i)" sub-points
  "(1)" before the first article              recitals
Like the GCC parser, a number opens a section only if it is the valid next number at its
level; other candidates stay text and are reported.

Editorial apparatus is separated from the legal text, by rule, and counted in the report:
  - EUR-Lex consolidation markers (a line with only "▼B"/"▼M1", inline "►M1 ... ◄") are removed;
  - legislation.gov.uk amendment markers ("F15", removed by font in stage 1) are removed, together
    with the square brackets they open; the amendment notes themselves are kept as sections;
  - footnotes ("(1) OJ C ...") and annotation blocks ("Textual Amendments", ...) become their own
    sections, so they never split a sentence of the legal text.

Section paths (doc_id prefix omitted): front, rec4, formula, ch3, art7, art7.1, art7.1.a,
art5.1.c.i, signature, annex, annex/<heading-slug>, fn3, art7-notes.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from boarding_pass.corpus.gcc import CONNECTOR_RE, ends_item, slugify
from boarding_pass.corpus.pdf_lines import MARKER_SENTINEL, Line
from boarding_pass.corpus.sections import SectionDraft

ARTICLE_RE = re.compile(r"^Article\s*(\d{1,3})([a-z]?)$")
CHAPTER_RE = re.compile(r"^CHAPTER\s+([IVXL]+)$")
RECITAL_RE = re.compile(r"^\((\d{1,3})\)\s+(\S.*)$")
FORMULA_RE = re.compile(r"^(?:HAVE|HAS) ADOPTED THIS\b|^HAVE AGREED AS FOLLOWS\b")
SIGNATURE_RE = re.compile(r"^(?:Done at|DONE at|IN WITNESS WHEREOF)\b")
ANNEX_RE = re.compile(r"^ANNEX(?:\s+([IVX]+))?$")
FOOTNOTE_RE = re.compile(r"^\((\d{1,3})\)\s+\S")
NOTE_HEADING_RE = re.compile(
    r"^(?:Textual Amendments|Modifications etc\.|Commencement Information|Editorial Information|"
    r"Marginal Citations|Changes to legislation:?)"
)
NOTE_ITEM_RE = re.compile(r"^[FCIEM]\d+\s")  # one annotation inside a block, e.g. "F15 Art. 7(1) ..."
# Consolidation markers: ▼B, ▼M1, ►M1 ... ◄ (also A1 for acts of accession, C1 for corrigenda).
MARKER_ONLY_RE = re.compile(r"^(?:[▼►◄]\s*(?:B|[MAC]\d+)?\s*)+$")
INLINE_MARKER_RE = re.compile(r"[►▼]\s*(?:B|[MAC]\d+)\b\s*|\s*◄")
ROMAN = ["i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii"]
LETTERS = list("abcdefghijklmnopqrstuvwxyz")


@dataclass
class _ListLevel:
    """One open list of points: its kind, last label, owning section and the last item's x0."""

    kind: str  # "letter" | "roman"
    last: str
    owner: str  # path of the section the items hang under
    owner_level: int
    item: "_Open"
    x0: float
    text_indent: float | None = None  # where wrapped item text starts, relative to the column margin

    def next_label(self) -> str | None:
        seq = LETTERS if self.kind == "letter" else ROMAN
        i = seq.index(self.last)
        return seq[i + 1] if i + 1 < len(seq) else None
SMALL = 0.93  # a line printed below this share of body size may be a note
CENTRED_MARGIN = 8.0  # pt away from both column margins = centred (titles)
MARGIN_TOLERANCE = 2.0  # pt; two text positions closer than this are the same position
BULLETS = ("•", "—", "–")


@dataclass(frozen=True)
class LawStyle:
    """How a publisher prints paragraph and point numbers."""

    para_re: re.Pattern  # groups: number, optional letter ("1A" inserted by amendment)
    label_re: re.Pattern  # point label: a letter or a roman numeral
    point_indent: float | None  # a first-level point starts this far right of the margin (None: no check)
    nest_indent: float | None  # a nested letter list starts this far right of its parent's label (None: no check)


EURLEX = LawStyle(
    para_re=re.compile(r"^(\d{1,2})([a-z]?)\.\s+\S"),
    label_re=re.compile(r"^\(([a-z]{1,4})\)\s+\S"),
    point_indent=None,  # "(a)" in brackets is unambiguous
    nest_indent=None,
)
UK_LEGISLATION = LawStyle(
    para_re=re.compile(r"^(\d{1,2})([A-Z]?)(?:\s+\S|\.{3})"),  # "2 . . ." = an omitted paragraph
    label_re=re.compile(r"^\(?([a-z]{1,4})\)?\s+\S"),
    point_indent=5.0,  # paragraph text wraps onto the margin, points are indented
    nest_indent=25.0,  # point text wraps with a ~17 pt hanging indent; nested labels sit deeper
)
STYLES = {"eurlex": EURLEX, "uk": UK_LEGISLATION}


# --- cleaning ----------------------------------------------------------------------------------


@dataclass
class CleanStats:
    marker_lines: int = 0  # lines holding only consolidation markers
    inline_markers: int = 0  # ►M1 / ◄ inside lines
    amendment_brackets: int = 0  # [ ... ] pairs opened by a removed amendment marker
    amendment_markers: int = 0  # removed amendment markers (F15, ...)


def clean_lines(lines: list[Line]) -> tuple[list[Line], CleanStats]:
    stats = CleanStats()
    out: list[Line] = []
    stack: list[str] = []  # "F" for a bracket opened by an amendment marker, "N" otherwise
    for line in lines:
        text = line.text
        if MARKER_ONLY_RE.match(text):
            stats.marker_lines += 1
            continue
        text, n = INLINE_MARKER_RE.subn("", text)
        stats.inline_markers += n
        if MARKER_SENTINEL in text or "[" in text or "]" in text:
            chars: list[str] = []
            i = 0
            touched = False
            while i < len(text):
                c = text[i]
                if c == "[" and text[i + 1 : i + 2] == MARKER_SENTINEL:
                    stack.append("F")
                    stats.amendment_brackets += 1
                    stats.amendment_markers += 1
                    touched = True
                    i += 2
                    continue
                if c == MARKER_SENTINEL:
                    stats.amendment_markers += 1
                    touched = True
                elif c == "[":
                    stack.append("N")
                    chars.append(c)
                elif c == "]" and stack:
                    if stack.pop() == "F":
                        touched = True
                    else:
                        chars.append(c)
                else:
                    chars.append(c)
                i += 1
            text = "".join(chars)
            if touched:
                text = re.sub(r"\s+([,;:)]|\.(?!\.))", r"\1", re.sub(r"\s{2,}", " ", text)).strip()
        text = text.strip()
        if text:
            out.append(Line(**{**line.__dict__, "text": text}))
    return out, stats


# --- parsing -----------------------------------------------------------------------------------


_COMPOUND_RE = re.compile(r"\b[A-Za-z]+-[A-Za-z]+\b")


def hyphenated_compounds(lines: list[Line]) -> set[str]:
    """Hyphenated words printed whole on one line somewhere in the document (lower case)."""
    return {m.group().lower() for line in lines for m in _COMPOUND_RE.finditer(line.text)}


def join_text(parts: list[str], newline_re: re.Pattern | None = None, compounds: frozenset[str] = frozenset()) -> str:
    """Re-flow wrapped lines. A line-end hyphen before a lower-case word is a word break
    ("infringe-" + "ments"), unless the document prints that compound with its hyphen elsewhere
    ("re-" + "routing" stays "re-routing")."""
    out = ""
    for part in parts:
        if not out:
            out = part.lstrip("\n")
        elif part.startswith("\n"):
            out += part
        elif part.startswith(BULLETS) or (newline_re is not None and newline_re.match(part)):
            out += "\n" + part
        elif (m := re.search(r"([A-Za-z]+)-$", out)) and part[:1].islower():
            first = re.match(r"[A-Za-z]+", part)
            keep = first is not None and f"{m.group(1)}-{first.group()}".lower() in compounds
            out = (out if keep else out[:-1]) + part
        else:
            out += " " + part
    return out


def roman_to_int(roman: str) -> int:
    values = {"I": 1, "V": 5, "X": 10, "L": 50}
    total = 0
    for a, b in zip(roman, roman[1:] + " "):
        total += -values[a] if b != " " and values[a] < values[b] else values[a]
    return total


@dataclass
class _Open:
    kind: str
    path: str
    parent: str | None
    level: int
    head: list[str] = field(default_factory=list)  # heading lines ("Article 7", title)
    body: list[str] = field(default_factory=list)
    pages: set[int] = field(default_factory=set)

    def render(self, compounds: frozenset[str] = frozenset()) -> tuple[str, str]:
        title = " ".join(self.head[1:]) if self.kind in ("article", "chapter", "annex") else ""
        if self.kind in ("fn", "notes"):
            return title, join_text(self.body, NOTE_ITEM_RE, compounds)
        if self.kind == "annex-part":
            body = [join_text(self.body, compounds=compounds)] if self.body else []
            return " ".join(self.head), "\n".join([" ".join(self.head)] + body)
        head = "\n".join([self.head[0], title] if title else self.head[:1]) if self.head else ""
        body = join_text(self.body, compounds=compounds)
        return title, "\n".join(p for p in (head, body) if p)


@dataclass
class LawParse:
    drafts: list[SectionDraft]
    warnings: list[str]
    moves: list[str]  # closing clauses moved from a list item to its parent (for review)
    stats: CleanStats
    source_chars: int  # non-space characters of the cleaned lines (coverage denominator)
    article_titles: dict[str, str]


def _centred(line: Line) -> bool:
    return line.x0 - line.col_x0 > CENTRED_MARGIN and line.col_x1 - line.x1 > CENTRED_MARGIN


def _annex_heading(line: Line, prev: Line | None, spacing: float) -> bool:
    """A heading inside an annex: short, starts upper-case, no closing punctuation, after a gap."""
    if prev is None or not line.text[:1].isupper() or line.text[-1] in ".,;:":
        return False
    short = line.x1 < line.col_x1 - 0.25 * (line.col_x1 - line.col_x0)
    gap = line.page != prev.page or line.top - prev.top > 1.6 * spacing
    return short and gap


def parse_law(lines: list[Line], body_size: float, style: LawStyle) -> LawParse:
    lines, stats = clean_lines(lines)
    warnings: list[str] = []
    moves: list[str] = []
    depth_indent: dict[int, Counter] = {}  # list depth -> text positions seen anywhere in the document
    opened: dict[str, _Open] = {}
    order: list[str] = []

    def open_(kind: str, path: str, parent: str | None, level: int) -> _Open:
        if path in opened:  # e.g. a second notes block for the same article
            return opened[path]
        section = _Open(kind, path, parent, level)
        opened[path] = section
        order.append(path)
        return section

    current = open_("front", "front", None, 1)
    article: _Open | None = None
    chapter: _Open | None = None
    in_title = False
    last_recital = 0
    last_article: tuple[int, str] | None = None
    para: _Open | None = None
    last_para: tuple[int, str] = (0, "")
    lists: list[_ListLevel] = []  # open point lists, outermost first
    phase = "front"  # front -> body -> signature -> annex
    note: _Open | None = None
    note_page = 0
    prev_line: Line | None = None
    spacings = [b.top - a.top for a, b in zip(lines, lines[1:]) if a.page == b.page and 0 < b.top - a.top < 20]
    spacing = sorted(spacings)[len(spacings) // 2] if spacings else 10.0

    def reject(line: Line, what: str, label: str, expected: str) -> None:
        warnings.append(f"p{line.page}: {what} '{label}' not taken (expected {expected}); kept as text")

    for line in lines:
        text = line.text
        small = line.size < SMALL * body_size

        # --- notes: footnotes and annotation blocks, kept apart from the legal text ---
        if small and (FOOTNOTE_RE.match(text) or NOTE_HEADING_RE.match(text)):
            if NOTE_HEADING_RE.match(text):
                anchor = article.path if article and phase == "body" else current.path
                note = open_("notes", f"{anchor}-notes", anchor, opened[anchor].level + 1)
            else:
                n = FOOTNOTE_RE.match(text).group(1)
                path, k = f"fn{n}", 1
                while path in opened:
                    k += 1
                    path = f"fn{n}-{k}"
                note = open_("fn", path, None, 1)
            note.body.append(text)
            note.pages.add(line.page)
            note_page = line.page
            continue
        # A note continues on the next small line; across a page break only if that line is
        # itself an annotation item (footnotes end at the bottom of their page).
        if note is not None and small and (line.page == note_page or NOTE_ITEM_RE.match(text)):
            note_page = line.page
            note.body.append(text)
            note.pages.add(line.page)
            continue
        note = None

        # --- headings and numbered units ---
        if phase in ("front", "body") and FORMULA_RE.match(text):
            current = open_("formula", "formula", None, 1)
            current.body.append(text)
            current.pages.add(line.page)
            in_title = False
            continue

        if phase in ("front", "body") and SIGNATURE_RE.match(text):
            phase, article, para, in_title = "signature", None, None, False
            lists = []
            current = open_("signature", "signature", None, 1)
            current.body.append(text)
            current.pages.add(line.page)
            continue

        m = ANNEX_RE.match(text)
        if m and phase != "front":
            phase, article, para, in_title = "annex", None, None, False
            lists = []
            path = f"annex{roman_to_int(m.group(1))}" if m.group(1) else "annex"
            current = open_("annex", path, None, 1)
            current.head.append(text)
            current.pages.add(line.page)
            annex_root = current
            prev_line = line
            continue

        if phase == "annex":
            if current.kind == "annex" and len(current.head) == 1 and not current.body and text[-1] not in ".,;:":
                current.head.append(text)  # the annex's own title, right after "ANNEX"
            elif _annex_heading(line, prev_line, spacing):
                current = open_("annex-part", f"{annex_root.path}/{slugify(text)}", annex_root.path, 2)
                current.head.append(text)
            else:
                current.body.append(text)
            current.pages.add(line.page)
            prev_line = line
            continue

        if phase == "signature":
            current.body.append(text)
            current.pages.add(line.page)
            continue

        m = CHAPTER_RE.match(text)
        if m:
            phase = "body"
            chapter = current = open_("chapter", f"ch{roman_to_int(m.group(1))}", None, 1)
            article, para, in_title = None, None, True
            lists = []
            current.head.append(text)
            current.pages.add(line.page)
            continue

        m = ARTICLE_RE.match(text)
        if m:
            num, letter = int(m.group(1)), m.group(2)
            ok = (
                (last_article is None and num == 1 and not letter)
                or (last_article is not None and num == last_article[0] + 1 and not letter)
                or (last_article is not None and num == last_article[0] and letter and letter > last_article[1])
            )
            # A heading alone on its line is reliable, so a small forward jump is accepted as
            # printed (an article deleted by an amendment) and reported.
            jump = last_article is not None and not letter and last_article[0] + 1 < num <= last_article[0] + 3
            if jump:
                skipped = ", ".join(str(n) for n in range(last_article[0] + 1, num))
                warnings.append(f"p{line.page}: 'Article {num}' accepted although Article {skipped} is not printed")
            if ok or jump:
                phase, last_article = "body", (num, letter)
                parent = chapter.path if chapter else None
                article = current = open_("article", f"art{num}{letter}", parent, (chapter.level + 1) if chapter else 1)
                para, last_para, in_title = None, (0, ""), True
                lists = []
                current.head.append(text)
                current.pages.add(line.page)
                continue
            expected = f"{last_article[0] + 1}" if last_article else "1"
            reject(line, "article", text, expected)

        if in_title and (line.bold or _centred(line)) and len(current.head) < 4:
            current.head.append(text)
            current.pages.add(line.page)
            continue
        in_title = False

        if phase == "front":
            m = RECITAL_RE.match(text)
            if m and int(m.group(1)) == last_recital + 1:
                last_recital += 1
                current = open_("recital", f"rec{last_recital}", None, 1)
                current.body.append(text)
                current.pages.add(line.page)
                continue

        if article is not None:
            # paragraph 1., 2. ... (or 1A inserted by an amendment)
            m = style.para_re.match(text)
            if m:
                num, letter = int(m.group(1)), m.group(2)
                if (num == last_para[0] + 1 and not letter) or (num == last_para[0] and letter and letter > last_para[1]):
                    last_para, lists = (num, letter), []
                    para = current = open_("para", f"{article.path}.{num}{letter}", article.path, article.level + 1)
                    current.body.append(text)
                    current.pages.add(line.page)
                    continue
            # points: (a), (b) ... and (i), (ii) ..., nested to any depth
            m = style.label_re.match(text)
            if m:
                item = _open_point(m.group(1), line, lists, para or article, style, open_)
                if item is not None:
                    current = item
                    current.body.append(text)
                    current.pages.add(line.page)
                    continue
                if m.group(1) in LETTERS or m.group(1) in ROMAN:
                    expected = ", ".join(n for lv in reversed(lists) if (n := lv.next_label())) or "a or i"
                    if style.point_indent is None or line.x0 - line.col_x0 > style.point_indent:
                        reject(line, "point", m.group(1), expected)

        # A closing clause after a (nested) list belongs to the item whose text position it shares:
        # "b ... in— / i ... / ii ..., / unless ..." -> the "unless" clause belongs to b, and text
        # back on the column margin after a list belongs to the paragraph again.
        if lists and current.kind == "point" and current.body:
            target = _closing_target(line, lists, depth_indent, current.body)
            if target is not None:
                depth, owner = target
                del lists[depth:]
                moves.append(f"p{line.page}: {current.path} -> {(owner or para or article).path}: {text[:60]}")
                current = owner or para or article
                text = "\n" + text
            else:
                _learn_indent(line, lists, depth_indent)
        current.body.append(text)
        current.pages.add(line.page)

    # --- drafts, titles and references ---
    drafts: list[SectionDraft] = []
    titles: dict[str, str] = {}
    known = set(order)
    compounds = frozenset(hyphenated_compounds(lines))
    for path in order:
        o = opened[path]
        title, text = o.render(compounds)
        if o.kind == "article":
            titles[path] = title
        drafts.append(
            SectionDraft(
                path=path,
                parent_path=o.parent,
                level=o.level,
                label=law_label(path, o.head[0] if o.head else "", title, text),
                title=title,
                text=text,
                pages=sorted(o.pages),
                refs=find_refs(text, path, known),
                citation=law_citation(path, title),
            )
        )
    source_chars = sum(len(re.sub(r"\s+", "", line.text)) for line in lines)
    return LawParse(drafts, warnings, moves, stats, source_chars, titles)


# --- labels and citations ---
_UNNAMED = {"front": "Title and preamble", "formula": "Enacting formula", "signature": "Signature", "annex": "Annex"}
_ART_PATH_RE = re.compile(r"^art(\d{1,3}[a-z]?)((?:\.[0-9A-Za-z]+)*)$")
_PRINTED_LABEL_RE = re.compile(r"^(\(\d{1,3}\)|\(?[a-z]{1,4}\)|\d{1,2}[A-Z]?|[a-z]{1,4})(?=[\s.]|$)")


def int_to_roman(n: int) -> str:
    out = ""
    for value, numeral in ((10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        while n >= value:
            out, n = out + numeral, n - value
    return out


def law_citation(path: str, title: str = "") -> str:
    """Standard reference for a law section, from its path: art6.1.c.iii -> "Art. 6(1)(c)(iii)",
    art3.1A -> "Art. 3(1A)", rec7 -> "Recital 7", ch2 -> "Chapter II", art7-notes ->
    "Art. 7, annotations", fn1-2 -> "Footnote 1 (2)", annex/<slug> -> "Annex, <title>"."""
    if path.endswith("-notes"):
        return f"{law_citation(path[: -len('-notes')])}, annotations"
    if m := _ART_PATH_RE.match(path):
        return f"Art. {m.group(1)}" + "".join(f"({part})" for part in m.group(2).split(".")[1:])
    if m := re.match(r"^rec(\d+)$", path):
        return f"Recital {m.group(1)}"
    if m := re.match(r"^fn(\d+)(?:-(\d+))?$", path):
        return f"Footnote {m.group(1)}" + (f" ({m.group(2)})" if m.group(2) else "")
    if m := re.match(r"^ch(\d+)$", path):
        return f"Chapter {int_to_roman(int(m.group(1)))}"
    if m := re.match(r"^annex(\d+)$", path):
        return f"Annex {m.group(1)}"
    if path.startswith("annex/"):
        return f"Annex, {title}"
    if path in _UNNAMED:
        return _UNNAMED[path]
    raise ValueError(f"no citation rule for law path '{path}'")


def law_label(path: str, head: str, title: str, text: str) -> str:
    """The unit's designation as printed: "Article 7", "CHAPTER I", "1", "1A", "(c)" (EUR-Lex) or
    "c" (legislation.gov.uk), "(7)" for a recital or footnote; a name for unnumbered units."""
    if path.endswith("-notes"):
        return "Annotations"
    if re.match(r"^(art\d{1,3}[a-z]?|ch\d+)$", path):
        return head
    if path.startswith("annex/"):
        return title
    if path in _UNNAMED or re.match(r"^annex\d+$", path):
        return head or _UNNAMED.get(path, "")
    m = _PRINTED_LABEL_RE.match(text)
    if m is None:
        raise ValueError(f"no printed label at the start of '{path}': {text[:30]!r}")
    return m.group(1)


# "Article 7(1)(b)", "Articles 21, 22 and 23", "Article 5(1)(c)(iii)"; not "... of Regulation (EC) ..."
_REF_LIST_RE = re.compile(
    r"\bArticles?\s+((?:\d{1,3}[a-z]?(?:\(\d{1,2}\))?(?:\([a-z]\))?(?:\([ivx]+\))?(?:,\s*|\s+(?:and|or|to)\s+)?)+)"
    r"(?!\s+of\s+(?!this\b))"
)
_REF_ITEM_RE = re.compile(r"(\d{1,3}[a-z]?)((?:\(\d{1,2}\))?)((?:\([a-z]\))?)((?:\([ivx]+\))?)")


def find_refs(text: str, own_path: str, known: set[str]) -> list[str]:
    refs: list[str] = []
    for m in _REF_LIST_RE.finditer(text):
        for item in _REF_ITEM_RE.finditer(m.group(1)):
            parts = [f"art{item.group(1)}"] + [g.strip("()") for g in item.groups()[1:] if g]
            # deepest existing path: art5.1.c -> art5.1 -> art5
            for k in range(len(parts), 0, -1):
                path = ".".join(parts[:k])
                if path in known:
                    if path != own_path and not own_path.startswith(path + ".") and path not in refs:
                        refs.append(path)
                    break
    return refs


def _open_point(label: str, line: Line, lists: list[_ListLevel], owner: _Open, style: LawStyle, open_) -> _Open | None:
    """Open the point `label` if it continues an open list or validly starts a nested one.

    1. Innermost list whose next label is `label` -> a sibling (deeper lists are closed).
       Letters win over romans: after (h), "(i)" is the letter i.
    2. Otherwise "a" or "i" starts a new list under the innermost open item (or under the
       paragraph/article if no list is open); a nested "a" must also be clearly indented.
    """
    if style.point_indent is not None and line.x0 - line.col_x0 <= style.point_indent:
        return None
    for depth in range(len(lists) - 1, -1, -1):
        level = lists[depth]
        if level.next_label() == label and (level.kind == "letter" or label not in LETTERS or
                                             not any(lv.kind == "letter" and lv.next_label() == label for lv in lists)):
            del lists[depth + 1 :]
            level.last, level.x0 = label, line.x0
            level.item = open_("point", f"{level.owner}.{label}", level.owner, level.owner_level + 1)
            return level.item
    if label in ("a", "i"):
        parent = lists[-1].item if lists else owner
        # A wrapped line may start with the word "a" (never "i"): a nested letter list must be
        # indented clearly beyond its parent's label.
        if label == "a" and lists and style.nest_indent is not None and line.x0 - lists[-1].x0 < style.nest_indent:
            return None
        kind = "letter" if label == "a" else "roman"
        item = open_("point", f"{parent.path}.{label}", parent.path, parent.level + 1)
        lists.append(_ListLevel(kind, label, parent.path, parent.level, item, line.x0))
        return item
    return None


def _indent_of(level: _ListLevel, depth: int, depth_indent: dict[int, Counter]) -> float | None:
    """Text position of a list level: learned from its own wrapped lines, else the document's
    most common position for that depth."""
    if level.text_indent is not None:
        return level.text_indent
    seen = depth_indent.get(depth)
    return float(seen.most_common(1)[0][0]) if seen else None


def _learn_indent(line: Line, lists: list[_ListLevel], depth_indent: dict[int, Counter]) -> None:
    level = lists[-1]
    if level.text_indent is None and line.x0 > level.x0 + MARGIN_TOLERANCE:  # a wrapped line of this item
        level.text_indent = line.x0 - line.col_x0
        depth_indent.setdefault(len(lists) - 1, Counter())[round(level.text_indent)] += 1


def _closing_target(line: Line, lists: list[_ListLevel], depth_indent: dict[int, Counter], body: list[str]):
    """(depth to cut the list stack at, item to continue) when `line` closes a list, else None.
    The item None means the paragraph (or article) itself: text back on the column margin."""
    if not ends_item(body) or CONNECTOR_RE.match(line.text.strip()):
        return None
    offset = line.x0 - line.col_x0
    own = _indent_of(lists[-1], len(lists) - 1, depth_indent)
    if own is not None and abs(offset - own) <= MARGIN_TOLERANCE:
        return None  # an ordinary wrapped line of the current item
    for depth in range(len(lists) - 2, -1, -1):
        outer = _indent_of(lists[depth], depth, depth_indent)
        if outer is not None and abs(offset - outer) <= MARGIN_TOLERANCE:
            return depth + 1, lists[depth].item
    if abs(offset) <= MARGIN_TOLERANCE:
        return 0, None
    return None
