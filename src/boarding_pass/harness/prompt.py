"""Prompt templates for rungs 0-2: slots, the write-tool list, documents, identity placeholders.

A template file has a `===system===` part and a `===user===` part. Slots use double braces:
  {{case_file}}      render_case_file(task)
  {{message}}        task.message
  {{write_tools}}    the write tools, generated from the Pydantic models in tools/signatures.py
  {{retrieved}}      the sections a search found for this task (rung 2b, retrieval/context.py)
  {{doc:<doc_id>}}   that document's sections from data/private/sections.parquet, in reading order
An unknown slot is an error. Slots are filled in one pass, so text a slot inserts is never read as a
slot itself.

Identity placeholders ({AIRLINE}, {COMPANY_HU}, ..., single braces) are replaced in the FINAL
messages, case file and customer message included, with the values of the git-ignored
data/private/identity.yaml, by plain string replacement (the case file is JSON full of braces). A
missing file or key, or any {UPPER_CASE} placeholder left afterwards, fails the run before any model
call. The rendered messages must not contain the synthetic documents' notice (checked with the corpus
build's own phrase list).
"""

from __future__ import annotations

import re
import types
import typing
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any, Literal

import duckdb
import yaml

from boarding_pass.corpus.markdown_docs import forbidden_phrases
from boarding_pass.env.layout import REPO_ROOT
from boarding_pass.tasks.casefile import render_case_file
from boarding_pass.tasks.schema import Task
from boarding_pass.tools.signatures import WRITE_TOOLS

IDENTITY_PATH = REPO_ROOT / "data" / "private" / "identity.yaml"
IDENTITY_KEYS = ("AIRLINE", "COMPANY_HU", "COMPANY_UK", "COMPANY_MT", "CARRIER_HU", "CARRIER_UK", "CARRIER_MT")
SECTIONS_PATH = REPO_ROOT / "data" / "private" / "sections.parquet"
SYNTHETIC_DIR = REPO_ROOT / "data" / "public" / "synthetic"

_PART_RE = re.compile(r"^===(system|user)===[ \t]*$", re.MULTILINE)
_SLOT_RE = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")
_LEFTOVER_RE = re.compile(r"\{[A-Z][A-Z0-9_]*\}")


class PromptError(Exception):
    """The prompt cannot be built. Messages never contain identity values."""


# --- template file ----------------------------------------------------------------------------------

def read_template(path: Path) -> dict[str, str]:
    """{"system": ..., "user": ...} from a template file; both parts are required, once each."""
    if not path.exists():
        raise PromptError(f"prompt template not found: {path}")
    text = path.read_text(encoding="utf-8")
    marks = list(_PART_RE.finditer(text))
    names = [m.group(1) for m in marks]
    if sorted(names) != ["system", "user"]:
        raise PromptError(f"{path}: needs one ===system=== and one ===user=== line, found {names or 'none'}")
    if text[:marks[0].start()].strip():
        raise PromptError(f"{path}: text before the first ===...=== line")
    parts = {}
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        parts[m.group(1)] = text[m.end():end].strip("\n")
    return parts


# --- identity -----------------------------------------------------------------------------------------

def load_identity(path: Path = IDENTITY_PATH) -> dict[str, str]:
    if not path.exists():
        raise PromptError(f"identity file not found: {path} (copy the placeholder keys there with their real values)")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise PromptError(f"{path}: must be a YAML mapping of {', '.join(IDENTITY_KEYS)}")
    missing = [k for k in IDENTITY_KEYS if not isinstance(data.get(k), str) or not data[k].strip()]
    if missing:
        raise PromptError(f"{path}: missing or empty key(s): {', '.join(missing)}")
    return {k: data[k] for k in IDENTITY_KEYS}


def apply_identity(text: str, identity: dict[str, str]) -> str:
    for key in IDENTITY_KEYS:
        text = text.replace("{" + key + "}", identity[key])
    left = sorted(set(_LEFTOVER_RE.findall(text)))
    if left:
        raise PromptError(f"placeholder(s) left after identity replacement: {', '.join(left)}")
    return text


# --- {{write_tools}} ----------------------------------------------------------------------------------

def _type_text(annotation: Any) -> str:
    origin = typing.get_origin(annotation)
    if origin is Literal:
        return " | ".join(f'"{v}"' if isinstance(v, str) else str(v) for v in typing.get_args(annotation))
    if origin in (typing.Union, types.UnionType):
        args = typing.get_args(annotation)
        parts = [_type_text(a) for a in args if a is not type(None)]
        return " or ".join(parts) + (" or null" if type(None) in args else "")
    if origin is list:
        (item,) = typing.get_args(annotation)
        return f"list of {_type_text(item)}s"
    return {int: "integer", str: "string", Decimal: "number", float: "number", bool: "boolean"}.get(
        annotation, getattr(annotation, "__name__", str(annotation)))


def _field_text(field: Any) -> str:
    text = _type_text(field.annotation)
    notes = []
    for meta in field.metadata:  # pydantic's constraint objects (Ge, Gt, MinLen, decimal_places)
        if getattr(meta, "ge", None) is not None:
            text += f" >= {meta.ge}"
        elif getattr(meta, "gt", None) is not None:
            text += f" > {meta.gt}"
        elif getattr(meta, "min_length", None) is not None:
            notes.append(f"at least {meta.min_length}")
        elif getattr(meta, "decimal_places", None) is not None:
            notes.append(f"at most {meta.decimal_places} decimals")
    if not field.is_required():
        notes.append("optional" + ("" if field.default is None else f", default {field.default}"))
    if field.description:
        notes.append(field.description)
    return text + (f" ({', '.join(notes)})" if notes else "")


def render_write_tools() -> str:
    """One block per write tool: its name, its docstring if any, one line per argument with type and
    allowed values. Read from the Pydantic models, so the prompt cannot drift from the grader."""
    blocks = []
    for name, model in WRITE_TOOLS.items():
        lines = [name]
        doc = model.__dict__.get("__doc__")
        if doc:
            lines.append("  " + " ".join(doc.split()))
        for arg, field in model.model_fields.items():
            lines.append(f"  - {arg}: {_field_text(field)}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


# --- {{doc:<doc_id>}} ---------------------------------------------------------------------------------

@cache
def _sections(path: Path) -> dict[str, list[tuple[int, str, str]]]:
    if not path.exists():
        raise PromptError(f"sections table not found: {path} (run `boarding-pass corpus build`)")
    rows = duckdb.connect().execute(
        "SELECT doc_id, level, title, text FROM read_parquet(?) ORDER BY doc_id, ord", [str(path)]).fetchall()
    docs: dict[str, list[tuple[int, str, str]]] = {}
    for doc_id, level, title, text in rows:
        docs.setdefault(doc_id, []).append((level or 0, title or "", text or ""))
    return docs


def render_doc(doc_id: str, sections_path: Path = SECTIONS_PATH) -> str:
    """The document's sections in reading order (`ord`). A section whose text starts with its title
    line is a heading: the title becomes a Markdown heading (level 0 = ##, level 1 = ###, ..., so the
    document nests under the template's own # heading) and the rest of its text follows. Any other
    section is its text as it is. Text is never rewritten, summarised or dropped."""
    docs = _sections(sections_path)
    if doc_id not in docs:
        raise PromptError(f"unknown document in slot doc:{doc_id}")
    blocks = []
    for level, title, text in docs[doc_id]:
        first, _, rest = text.partition("\n")
        if title and first.strip() == title.strip():
            blocks.append("#" * min(level + 2, 6) + " " + title.strip() + ("\n\n" + rest if rest.strip() else ""))
        else:
            blocks.append(text)
    return "\n\n".join(blocks)


# --- rendering ------------------------------------------------------------------------------------------

def _check_notice(messages: list[dict[str, str]], docs_used: dict[str, str], synthetic_dir: Path) -> None:
    """The build's own forbidden list: notice sentences anywhere in the messages; the words that say a
    document is invented only inside the synthetic documents' rendered text (as in the build)."""
    whole = " ".join(" ".join(m["content"].split()) for m in messages).lower()
    for entry in forbidden_phrases(synthetic_dir):
        if isinstance(entry, str):
            if entry.lower() in whole:
                raise PromptError(f"the rendered prompt contains notice text: {entry[:50]!r}")
        else:
            term, doc_ids = entry
            for doc_id, text in docs_used.items():
                if doc_id in doc_ids and term.lower() in " ".join(text.split()).lower():
                    raise PromptError(f"document {doc_id} in the prompt contains {term!r}")


def render_messages(template_path: Path, task: Task, identity: dict[str, str], *,
                    sections_path: Path = SECTIONS_PATH, synthetic_dir: Path = SYNTHETIC_DIR,
                    retrieved: str | None = None) -> list[dict[str, str]]:
    """The system and user messages for one task, slots filled and identity placeholders replaced."""
    parts = read_template(template_path)
    docs_used: dict[str, str] = {}
    lazy: dict[str, str] = {}

    def fill(match: re.Match) -> str:
        slot = match.group(1)
        if slot == "case_file":
            if "case_file" not in lazy:
                lazy["case_file"] = render_case_file(task)
            return lazy["case_file"]
        if slot == "message":
            return task.message
        if slot == "write_tools":
            return render_write_tools()
        if slot == "retrieved":
            if not retrieved:
                raise PromptError(f"{template_path}: {{{{retrieved}}}} needs `retrieved` in the experiment config")
            return retrieved
        if slot.startswith("doc:"):
            doc_id = slot[4:].strip()
            docs_used[doc_id] = render_doc(doc_id, sections_path)
            return docs_used[doc_id]
        raise PromptError(f"{template_path}: unknown slot {{{{{slot}}}}}")

    messages = [{"role": role, "content": _SLOT_RE.sub(fill, parts[role])} for role in ("system", "user")]
    for m in messages:
        m["content"] = apply_identity(m["content"], identity)
    _check_notice(messages, docs_used, synthetic_dir)
    return messages


def show_messages(messages: list[dict[str, str]]) -> str:
    return "\n\n".join(f"===== {m['role']} =====\n{m['content']}" for m in messages)
