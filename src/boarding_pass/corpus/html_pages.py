"""Saved web pages (help centre, conditions-of-carriage page) -> sections.

Rule-based and verbatim: BeautifulSoup selects the page's main content, removes page chrome
(feedback widgets, recommended topics, buttons) and renders the rest as lines. Inline elements
(links, bold) stay inside their sentence; block elements (paragraphs, list items, headings) start
a new line; list items get "• " (as the page draws them). The selectors are logged in
docs/corpus_build_log.md.

Two page layouts:
- help:       sections = the article's top-level blocks: the untitled intro -> `intro`; a block
              with a heading (an h3 or a collapsible panel's header) -> slug of the heading.
- conditions: one section per operating company in scope (`hu`, `uk`, `mt`, from the heading's
              country, so no company name reaches an ID; out-of-scope companies are left out)
              and the notice under a company as `notice-unenforced-clauses`, citing the
              company's GCC clauses as references.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from bs4 import BeautifulSoup, NavigableString, Tag

from boarding_pass.corpus.gcc import slugify
from boarding_pass.corpus.sections import SectionDraft

# Never content: removed before rendering.
ALWAYS_REMOVE = "script, style, noscript, svg, template"
# Page chrome inside the content area: removed, and listed in the report.
CHROME = "button, div.help-center-feedback, section.accordion-item__body__footer, nav"
HELP_ROOT = "main main div.self-service-helpcenter"
HELP_TITLE = "header.content__page-title h1"
HELP_STOP_HEADING = "Recommended topics"  # this block and everything after it is page chrome
PANEL_HEADER = "div.accordion-header"
CONDITIONS_ROOT = "article#info"
CONDITIONS_TITLE = "h1"
NOTICE_RE = re.compile(r"\bnot to enforce\b", re.I)
CLAUSE_RE = re.compile(r"\b\d{1,2}(?:\.\d{1,3}){1,4}\b")
# Operating company code from the country in the company's heading.
COMPANY_CODES = {"Hungary": "hu", "UK": "uk", "Malta": "mt", "Abu Dhabi": "ad"}
# Companies out of scope: their whole block (heading to the next company heading) is left out and
# counted in the report. ad: ceased operations; the corpus has no gcc-ad document.
EXCLUDED_COMPANIES = {"ad"}

BLOCK_TAGS = {
    "p", "div", "section", "article", "aside", "header", "footer", "ul", "ol", "li", "table", "tr",
    "h1", "h2", "h3", "h4", "h5", "h6", "dl", "dt", "dd", "blockquote", "hr",
}
_SPACES = re.compile(r"[ \t\r\f\v ​‎‏]+")


@dataclass
class Item:
    kind: str  # "h1".."h6", "li", "text"
    text: str


@dataclass
class HtmlParse:
    drafts: list[SectionDraft]
    lines: list[str]  # all rendered content lines, in order (coverage is measured against them)
    removed: Counter = field(default_factory=Counter)  # page chrome removed: excerpt -> count
    warnings: list[str] = field(default_factory=list)


def load(path: Path) -> BeautifulSoup:
    soup = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
    for tag in soup.select(ALWAYS_REMOVE):
        tag.decompose()
    return soup


def _clean(text: str) -> str:
    return _SPACES.sub(" ", text.replace("\n", " ")).strip()


def render(el: Tag) -> list[Item]:
    """Lines of an element: inline content joined, a new line at every block element and <br>."""
    items: list[Item] = []
    buf: list[str] = []
    kind = "text"
    bullet_used = False  # a list item's bullet goes on its first line only (<br> continues the item)

    def flush() -> None:
        nonlocal buf, bullet_used
        text = _clean("".join(buf))
        if text:
            items.append(Item("text" if kind == "li" and bullet_used else kind, text))
            bullet_used = bullet_used or kind == "li"
        buf = []

    def walk(node: Tag) -> None:
        nonlocal kind, bullet_used
        for child in node.children:
            if isinstance(child, NavigableString):
                if type(child) is NavigableString:  # text only: no comments or doctype
                    buf.append(str(child))
            elif child.name == "br":
                flush()
            elif child.name in BLOCK_TAGS:
                flush()
                saved, kind = kind, child.name if child.name in ("li", "h1", "h2", "h3", "h4", "h5", "h6") else kind
                if child.name == "li":
                    bullet_used = False
                walk(child)
                flush()
                kind = saved
            else:
                walk(child)

    walk(el)
    flush()
    return items


def _as_line(item: Item) -> str:
    return f"• {item.text}" if item.kind == "li" else item.text


def _remove_chrome(root: Tag, removed: Counter) -> None:
    for tag in root.select(CHROME):
        text = _clean(tag.get_text(" "))
        if text:
            removed[text[:60]] += 1
        tag.decompose()


def parse_help_page(soup: BeautifulSoup) -> HtmlParse:
    root = soup.select_one(HELP_ROOT)
    if root is None:
        raise ValueError(f"help page: content root '{HELP_ROOT}' not found")
    removed: Counter = Counter()
    title_el = root.select_one(HELP_TITLE)
    if title_el is None:
        raise ValueError(f"help page: title '{HELP_TITLE}' not found")
    title = _clean(title_el.get_text())
    _remove_chrome(root, removed)

    drafts: list[SectionDraft] = []
    lines: list[str] = [title]
    stopped = False
    for block in root.find_all(recursive=False):
        if block is title_el or block.find(lambda t: t is title_el):
            continue
        heading_el = block.select_one(f"{PANEL_HEADER}, h3")
        heading = _clean(heading_el.get_text(" ")) if heading_el else ""
        if stopped or heading == HELP_STOP_HEADING:
            stopped = True
            if (text := _clean(block.get_text(" "))):
                removed[text[:60]] += 1
            continue
        body = [_as_line(i) for i in render(block)]
        if not body:
            continue
        lines += body
        if heading_el is None:
            if drafts:  # an untitled block after a headed one continues it
                drafts[-1].text += "\n" + "\n".join(body)
                continue
            path, sec_title, body = "intro", title, [title] + body
            citation = "Introduction"
        else:
            path, sec_title = slugify(heading.rstrip(":")), heading.rstrip(":")
            citation = sec_title
        drafts.append(
            SectionDraft(path=path, parent_path=None, level=1, label="", title=sec_title,
                         text="\n".join(body), pages=[1], citation=citation)
        )
    return HtmlParse(drafts, lines, removed)


def parse_conditions_page(soup: BeautifulSoup) -> HtmlParse:
    root = soup.select_one(CONDITIONS_ROOT)
    if root is None:
        raise ValueError(f"conditions page: content root '{CONDITIONS_ROOT}' not found")
    removed: Counter = Counter()
    _remove_chrome(root, removed)
    items = render(root)
    if not items or items[0].kind != "h1":
        raise ValueError(f"conditions page: title '{CONDITIONS_TITLE}' not found first")
    drafts = [SectionDraft(path="front", parent_path=None, level=0, label="", title=items[0].text,
                           text=items[0].text, pages=[1], citation="Title")]
    lines = [items[0].text]
    company: SectionDraft | None = None
    excluded: str | None = None  # code of the out-of-scope company whose block we are skipping
    for item in items[1:]:
        line = _as_line(item)
        if item.kind == "h3":
            codes = [c for word, c in COMPANY_CODES.items() if re.search(rf"\b{re.escape(word)}\b", item.text)]
            if len(codes) != 1:
                raise ValueError(f"conditions page: no single company code in heading {item.text!r}")
            excluded = codes[0] if codes[0] in EXCLUDED_COMPANIES else None
            if excluded:
                removed[f"out-of-scope company block ({excluded}): lines"] += 1
                company = None
                continue
            lines.append(line)
            company = SectionDraft(path=codes[0], parent_path=None, level=1, label=codes[0].upper(),
                                   title=item.text, text=item.text, pages=[1], citation=codes[0].upper())
            drafts.append(company)
            continue
        if excluded:
            removed[f"out-of-scope company block ({excluded}): lines"] += 1
            continue
        lines.append(line)
        if company is None:
            raise ValueError(f"conditions page: text before the first company heading: {item.text[:40]!r}")
        elif item.kind == "li":
            company.text += "\n" + line
        elif NOTICE_RE.search(item.text):
            refs = [f"gcc-{company.path}#{n}" for n in CLAUSE_RE.findall(item.text)]
            drafts.append(SectionDraft(path="notice-unenforced-clauses", parent_path=company.path, level=2,
                                       label="", title="Notice", text=line, pages=[1], refs=refs,
                                       citation=f"{company.path.upper()} notice"))
        else:
            raise ValueError(f"conditions page: unexpected text block {item.text[:40]!r}; extend the parser")
    return HtmlParse(drafts, lines, removed)
