"""Stage 1 for PDFs: turn each page into text lines that keep their font size and position.

pdfplumber gives every character with its font and coordinates. We group them into lines,
normalise a few typographic characters (non-breaking spaces, bullet glyphs), and remove page
furniture: page numbers and headers/footers that repeat across pages. Nothing is rewritten:
every kept character comes from the PDF.

Two extractors:
- `extract_pdf_lines`: pdfplumber's own line grouping. Used for the GCCs (single column).
- `extract_word_lines`: builds lines from words, with a small word-gap tolerance (some PDFs
  set words only ~3 pt apart, which pdfplumber's default merges into one word), and splits
  two-column pages at the page centre. Used for the laws.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import pdfplumber

# Bullet glyphs seen in Word-generated PDFs (some live in the Unicode private-use area).
BULLETS = "•●▪"
_SPACES = re.compile(r"[ \t  -  ]+")
_PAGE_NUMBER = re.compile(r"(page )?#( (of|/) #)?", re.I)


@dataclass(frozen=True)
class Line:
    page: int
    top: float  # distance from the top of the page, in PDF points
    x0: float  # left edge
    size: float  # most common font size on the line
    bold: bool
    text: str
    x1: float = 0.0  # right edge
    col_x0: float = 0.0  # left margin of the column the line sits in
    col_x1: float = 0.0  # right margin of that column


@dataclass
class Extraction:
    lines: list[Line]  # kept lines, in reading order
    removed: Counter  # furniture (digits shown as '#') -> how many times it was removed
    n_pages: int
    body_size: float  # the font size carrying most characters = body text
    n_tables: int  # tables pdfplumber detects (reported only; GCC tables are read as lines)
    chars_total: int  # characters on all lines before furniture removal
    chars_removed: int
    markers_removed: int = 0  # amendment markers dropped by font (extract_word_lines only)


def normalize_line(text: str) -> str:
    for bullet in BULLETS:
        text = text.replace(bullet, "•")
    return _SPACES.sub(" ", text).strip()


def furniture_key(text: str) -> str:
    """Page numbers change from page to page, so compare lines with their digits masked.

    Tokens are sorted because running headers often swap sides on odd and even pages
    ("17.2.2004 EN Official Journal L46/1" vs "L46/2 EN Official Journal 17.2.2004").
    """
    return " ".join(sorted(re.sub(r"\d+", "#", text).split()))


def remove_furniture(
    lines: list[tuple[Line, float]], n_pages: int, band: float = 0.08, min_share: float = 0.5
) -> tuple[list[Line], Counter]:
    """Split lines into kept lines and page furniture.

    `lines` pairs each line with its page height. A line is furniture if it sits in the top or
    bottom `band` of its page AND is either a bare page number, or its masked text appears in
    that band on at least `min_share` of the pages (a running header or footer).
    """

    def in_band(line: Line, height: float) -> bool:
        return line.top < band * height or line.top > (1 - band) * height

    pages_with: dict[str, set[int]] = defaultdict(set)
    for line, height in lines:
        if in_band(line, height):
            pages_with[furniture_key(line.text)].add(line.page)

    threshold = max(2, min_share * n_pages)
    kept: list[Line] = []
    removed: Counter = Counter()  # masked text as first printed -> count
    shown: dict[str, str] = {}
    for line, height in lines:
        key = furniture_key(line.text)
        repeated = len(pages_with[key]) >= threshold
        if in_band(line, height) and (_PAGE_NUMBER.fullmatch(key) or repeated):
            removed[shown.setdefault(key, re.sub(r"\d+", "#", line.text))] += 1
        else:
            kept.append(line)
    return kept, removed


def extract_pdf_lines(path: Path) -> Extraction:
    raw: list[tuple[Line, float]] = []
    n_tables = 0
    with pdfplumber.open(path) as pdf:
        n_pages = len(pdf.pages)
        for page_no, page in enumerate(pdf.pages, start=1):
            n_tables += len(page.find_tables())
            for text_line in page.extract_text_lines(return_chars=True, strip=True):
                chars = [c for c in text_line["chars"] if c["text"].strip()]
                text = normalize_line(text_line["text"])
                if not chars or not text:
                    continue
                size = Counter(round(c["size"], 1) for c in chars).most_common(1)[0][0]
                bold = 2 * sum("bold" in c["fontname"].lower() for c in chars) > len(chars)
                line = Line(page_no, round(text_line["top"], 1), round(text_line["x0"], 1), size, bold, text)
                raw.append((line, page.height))

    kept, removed = remove_furniture(raw, n_pages)
    size_weight: Counter = Counter()
    for line in kept:
        size_weight[line.size] += len(line.text)
    return Extraction(
        lines=kept,
        removed=removed,
        n_pages=n_pages,
        body_size=size_weight.most_common(1)[0][0] if size_weight else 0.0,
        n_tables=n_tables,
        chars_total=sum(len(line.text) for line, _ in raw),
        chars_removed=sum(len(line.text) for line, _ in raw) - sum(len(line.text) for line in kept),
    )


# --- word-based extraction (laws) ------------------------------------------------------------

WORD_GAP = 1.0  # pt; gaps inside a word are ~0, between words >= ~2.5 in the documents seen
ROW_TOLERANCE = 3.0  # pt; words whose tops differ by less are on the same row
GUTTER_HALF_WIDTH = 8.0  # pt either side of the page centre
# Amendment markers printed as small bold superscripts, e.g. "F15" in legislation.gov.uk PDFs.
MARKER_RE = re.compile(r"^F\d+$")
MARKER_SENTINEL = "\x00"  # stands where a marker was, so a following "[" ... "]" can be matched


def _is_bold(fontname: str) -> bool:
    return "bold" in fontname.lower()


def _line_from_words(words: list[dict], page_no: int) -> tuple[Line, int]:
    """Join words left to right. Returns the line and how many markers were replaced."""
    words = sorted(words, key=lambda w: w["x0"])
    weight: Counter = Counter()
    for w in words:
        weight[round(w["size"], 1)] += len(w["text"])
    size = weight.most_common(1)[0][0]
    parts: list[str] = []
    markers = 0
    prev_x1 = None
    for w in words:
        text = w["text"]
        if MARKER_RE.match(text) and _is_bold(w["fontname"]) and w["size"] < 0.75 * size:
            text = MARKER_SENTINEL
            markers += 1
        if prev_x1 is not None and w["x0"] - prev_x1 > WORD_GAP / 2:
            parts.append(" ")
        parts.append(text)
        prev_x1 = w["x1"]
    bold_chars = sum(len(w["text"]) for w in words if _is_bold(w["fontname"]))
    line = Line(
        page=page_no,
        top=round(min(w["top"] for w in words), 1),
        x0=round(words[0]["x0"], 1),
        size=size,
        bold=2 * bold_chars > sum(len(w["text"]) for w in words),
        text=normalize_line("".join(parts)),
        x1=round(max(w["x1"] for w in words), 1),
    )
    return line, markers


def _rows(words: list[dict]) -> list[list[dict]]:
    rows: list[list[dict]] = []
    for w in sorted(words, key=lambda w: (w["top"], w["x0"])):
        if rows and abs(w["top"] - rows[-1][0]["top"]) <= ROW_TOLERANCE:
            rows[-1].append(w)
        else:
            rows.append([w])
    return rows


def _page_lines(page, page_no: int, columns: int) -> tuple[list[tuple[Line, str]], int]:
    """Lines of one page in reading order, each tagged with its side: S(ingle), L, R or F(ull width)."""
    words = page.extract_words(
        x_tolerance=WORD_GAP, y_tolerance=ROW_TOLERANCE, keep_blank_chars=False, extra_attrs=["size", "fontname"]
    )
    markers = 0

    def make(ws: list[dict]) -> Line | None:
        nonlocal markers
        line, n = _line_from_words(ws, page_no)
        markers += n
        return line if line.text else None

    if columns == 1:
        return [(line, "S") for row in _rows(words) if (line := make(row))], markers

    # Two columns: a row with a word crossing the gutter is full width (titles, signatures);
    # otherwise it is split into a left and a right part. Reading order: full-width rows in
    # place; between them, all of the left column, then all of the right column.
    mid = page.width / 2
    lo, hi = mid - GUTTER_HALF_WIDTH, mid + GUTTER_HALF_WIDTH
    out: list[tuple[Line, str]] = []
    left: list[tuple[Line, str]] = []
    right: list[tuple[Line, str]] = []
    for row in _rows(words):
        if any(w["x0"] < hi and w["x1"] > lo for w in row):
            out += left + right
            left, right = [], []
            if line := make(row):
                out.append((line, "F"))
            continue
        if (ws := [w for w in row if w["x1"] <= mid]) and (line := make(ws)):
            left.append((line, "L"))
        if (ws := [w for w in row if w["x1"] > mid]) and (line := make(ws)):
            right.append((line, "R"))
    return out + left + right, markers


def _set_margins(tagged: list[tuple[Line, str]], body_size: float) -> list[Line]:
    """Column margins per side, over the whole document: the most common left edge of body-size
    lines (indented continuations and notes are a minority there) and the largest right edge."""
    margins: dict[str, tuple[float, float]] = {}
    for side in sorted({s for _, s in tagged}):
        body = [line for line, s in tagged if s == side and abs(line.size - body_size) < 0.6] or [
            line for line, s in tagged if s == side
        ]
        x0 = Counter(round(line.x0) for line in body).most_common(1)[0][0]
        margins[side] = (float(x0), max(line.x1 for line in body))
    if "F" in margins and "L" in margins and "R" in margins:
        margins["F"] = (margins["L"][0], margins["R"][1])
    return [Line(**{**line.__dict__, "col_x0": margins[s][0], "col_x1": margins[s][1]}) for line, s in tagged]


def extract_word_lines(path: Path, columns: int = 1, band: float = 0.11) -> Extraction:
    tagged: list[tuple[Line, str]] = []
    heights: list[float] = []
    n_tables = 0
    markers = 0
    with pdfplumber.open(path) as pdf:
        n_pages = len(pdf.pages)
        for page_no, page in enumerate(pdf.pages, start=1):
            n_tables += len(page.find_tables())
            lines, n = _page_lines(page, page_no, columns)
            markers += n
            tagged.extend(lines)
            heights.extend(page.height for _ in lines)

    size_weight: Counter = Counter()
    for line, _ in tagged:
        size_weight[line.size] += len(line.text)
    body_size = size_weight.most_common(1)[0][0] if size_weight else 0.0
    raw = list(zip(_set_margins(tagged, body_size), heights))
    kept, removed = remove_furniture(raw, n_pages, band=band)
    size_weight = Counter()
    for line in kept:
        size_weight[line.size] += len(line.text)
    total = sum(len(line.text) for line, _ in raw)
    return Extraction(
        lines=kept,
        removed=removed,
        n_pages=n_pages,
        body_size=size_weight.most_common(1)[0][0] if size_weight else 0.0,
        n_tables=n_tables,
        chars_total=total,
        chars_removed=total - sum(len(line.text) for line in kept),
        markers_removed=markers,
    )
