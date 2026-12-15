"""Stage 1 for PDFs: turn each page into text lines that keep their font size and position.

pdfplumber gives every character with its font and coordinates. We group them into lines,
normalise a few typographic characters (non-breaking spaces, bullet glyphs), and remove page
furniture: page numbers and headers/footers that repeat across pages. Nothing is rewritten:
every kept character comes from the PDF.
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


@dataclass
class Extraction:
    lines: list[Line]  # kept lines, in reading order
    removed: Counter  # furniture (digits shown as '#') -> how many times it was removed
    n_pages: int
    body_size: float  # the font size carrying most characters = body text
    n_tables: int  # tables pdfplumber detects (reported only; GCC tables are read as lines)
    chars_total: int  # characters on all lines before furniture removal
    chars_removed: int


def normalize_line(text: str) -> str:
    for bullet in BULLETS:
        text = text.replace(bullet, "•")
    return _SPACES.sub(" ", text).strip()


def furniture_key(text: str) -> str:
    """Page numbers change from page to page, so compare lines with their digits masked."""
    return re.sub(r"\d+", "#", text)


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
    removed: Counter = Counter()
    for line, height in lines:
        key = furniture_key(line.text)
        repeated = len(pages_with[key]) >= threshold
        if in_band(line, height) and (_PAGE_NUMBER.fullmatch(key) or repeated):
            removed[key] += 1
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
