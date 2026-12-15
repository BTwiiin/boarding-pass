"""Ruled tables read cell by cell with pdfplumber.

Reading a two-column table line by line interleaves its cells (a row's second line in the left
cell lands among the right cell's lines). For a table named in the document's layout, the
parser drops the lines inside the table's box and uses the cells instead. Cell text is verbatim:
only the order of the lines changes (left cell, then right cell).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber

from boarding_pass.corpus.pdf_lines import Line, normalize_line

BOX_MARGIN = 1.0  # pt around the table box when deciding whether a line sits inside it


@dataclass
class TableRow:
    cells: list[str]  # cell text, its printed lines joined with "\n"
    pages: list[int] = field(default_factory=list)


@dataclass
class Table:
    header: list[str]
    rows: list[TableRow]
    boxes: list[tuple[int, tuple[float, float, float, float]]]  # (page, (x0, top, x1, bottom))


def _cell(text: str | None) -> str:
    return "\n".join(line for raw in (text or "").split("\n") if (line := normalize_line(raw)))


def read_table(path: Path, pages: list[int]) -> Table:
    """One ruled table running over `pages` (1-based), exactly one table on each. Its first row is
    the header; a row whose first cell is empty continues the previous row (page break)."""
    header: list[str] = []
    rows: list[TableRow] = []
    boxes: list[tuple[int, tuple[float, float, float, float]]] = []
    with pdfplumber.open(path) as pdf:
        for n in pages:
            found = pdf.pages[n - 1].find_tables()
            if len(found) != 1:
                raise ValueError(f"{path.name} p{n}: expected one table, pdfplumber found {len(found)}")
            boxes.append((n, found[0].bbox))
            for i, raw in enumerate(found[0].extract()):
                cells = [_cell(c) for c in raw]
                if n == pages[0] and i == 0:
                    header = cells
                elif not cells[0] and rows:
                    prev = rows[-1]
                    prev.cells = ["\n".join(p for p in (a, b) if p) for a, b in zip(prev.cells, cells)]
                    prev.pages.append(n)
                else:
                    rows.append(TableRow(cells, [n]))
    return Table(header, rows, boxes)


def inside(line: Line, table: Table) -> bool:
    for page, (x0, top, x1, bottom) in table.boxes:
        if line.page == page and top - BOX_MARGIN <= line.top <= bottom + BOX_MARGIN and x0 - BOX_MARGIN <= line.x0 <= x1:
            return True
    return False
