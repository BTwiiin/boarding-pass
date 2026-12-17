"""Infrastructure for the hand-written rule table: facts, rule registration and citation traces.

The rules themselves live in rules/*.py and the facts in rules/facts.yaml; both are written by the
project owner. This module only provides:

- load_facts(): reads facts.yaml; every mapping with a `value` or `amount` must also have a `cite`.
- @rule(rule_id, cites=[...]): registers a rule function. Inside a trace(), calling it records the
  rule id and its static cites; cite(...) inside the rule body adds a requirement for the branch
  actually taken. Each static cite and each cite() call is one requirement: a list of
  interchangeable section IDs (a plain string = a one-element list).
- trace(): context manager yielding a Trace with .rules and .required_sections.
- load_rules(): imports every rules/*.py (as one package) so the rules register.
- check_cites(): which section IDs do not exist in the built corpus.
"""

from __future__ import annotations

import functools
import hashlib
import importlib.machinery
import importlib.util
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Any

import duckdb
import yaml

from boarding_pass.env.layout import REPO_ROOT

RULES_DIR = REPO_ROOT / "rules"
FACTS_PATH = RULES_DIR / "facts.yaml"
SECTIONS_PATH = REPO_ROOT / "data" / "private" / "sections.parquet"

Requirement = tuple[str, ...]  # interchangeable section IDs


class RulesetError(ValueError):
    def __init__(self, problems: list[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


class CorpusNotBuilt(FileNotFoundError):
    pass


# --- facts ------------------------------------------------------------------------------------------

def _resolve(path: str | Path) -> Path:
    path = Path(path)
    return path if path.is_absolute() else REPO_ROOT / path


def _valid_cite(cite: Any) -> bool:
    if isinstance(cite, str):
        return bool(cite.strip())
    return isinstance(cite, list) and bool(cite) and all(isinstance(c, str) and c.strip() for c in cite)


def load_facts(path: str | Path = FACTS_PATH) -> Any:
    """Any YAML structure. Every mapping holding `value` or `amount` must also hold `cite` (a section
    ID or a non-empty list of them); otherwise RulesetError naming the YAML path."""
    path = _resolve(path)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    problems: list[str] = []

    def walk(node: Any, where: str) -> None:
        if isinstance(node, dict):
            if ("value" in node or "amount" in node):
                if "cite" not in node:
                    problems.append(f"{path.name}: {where or '<root>'}: has value/amount but no cite")
                elif not _valid_cite(node["cite"]):
                    problems.append(f"{path.name}: {where or '<root>'}: cite must be a section ID or a list of them")
            for key, child in node.items():
                walk(child, f"{where}.{key}" if where else str(key))
        elif isinstance(node, list):
            for i, child in enumerate(node):
                walk(child, f"{where}[{i}]")

    walk(data, "")
    if problems:
        raise RulesetError(problems)
    return data


def fact_cites(facts: Any) -> list[str]:
    """Every section ID cited anywhere in a facts structure (stable order, no duplicates)."""
    out: dict[str, None] = {}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if "cite" in node:
                for c in [node["cite"]] if isinstance(node["cite"], str) else node["cite"]:
                    out.setdefault(c, None)
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(facts)
    return list(out)


# --- rules and traces -------------------------------------------------------------------------------

def _requirement(cite: str | Sequence[str]) -> Requirement:
    ids = (cite,) if isinstance(cite, str) else tuple(cite)
    if not ids or not all(isinstance(i, str) and i for i in ids):
        raise ValueError(f"a cite is a section ID or a non-empty list of them, not {cite!r}")
    return ids


@dataclass
class RuleInfo:
    rule_id: str
    cites: list[Requirement]
    func: Callable


@dataclass
class Trace:
    rules: list[str] = field(default_factory=list)
    required_sections: list[list[str]] = field(default_factory=list)
    _seen: set[frozenset[str]] = field(default_factory=set, repr=False)

    def _add_rule(self, rule_id: str) -> None:
        if rule_id not in self.rules:
            self.rules.append(rule_id)

    def _add_requirement(self, req: Requirement) -> None:
        key = frozenset(req)  # the same alternatives in another order are the same requirement
        if key not in self._seen:
            self._seen.add(key)
            self.required_sections.append(list(req))


_RULES: dict[str, RuleInfo] = {}
_TRACE: ContextVar[Trace | None] = ContextVar("trace", default=None)
_IN_RULE: ContextVar[int] = ContextVar("in_rule", default=0)


def rule(rule_id: str, cites: Sequence[str | Sequence[str]] = ()) -> Callable[[Callable], Callable]:
    """Register a rule function under rule_id (a duplicate id is an error)."""
    static = [_requirement(c) for c in cites]

    def decorate(func: Callable) -> Callable:
        if rule_id in _RULES:
            raise RulesetError([f"duplicate rule id {rule_id!r}"])

        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            tr = _TRACE.get()
            if tr is not None:
                tr._add_rule(rule_id)
                for req in static:
                    tr._add_requirement(req)
            token = _IN_RULE.set(_IN_RULE.get() + 1)
            try:
                return func(*args, **kwargs)
            finally:
                _IN_RULE.reset(token)

        wrapper.rule_id = rule_id  # type: ignore[attr-defined]
        _RULES[rule_id] = RuleInfo(rule_id, static, wrapper)
        return wrapper

    return decorate


def cite(section_id: str, *alternatives: str) -> None:
    """Inside a rule body: the branch taken needs this section (or one of the alternatives)."""
    if _IN_RULE.get() == 0:
        raise RuntimeError("cite() may only be called inside a @rule function")
    tr = _TRACE.get()
    if tr is not None:
        tr._add_requirement(_requirement((section_id, *alternatives)))


@contextmanager
def trace() -> Iterator[Trace]:
    """Record the rules called (in order, no duplicates) and the sections they require."""
    tr = Trace()
    token = _TRACE.set(tr)
    try:
        yield tr
    finally:
        _TRACE.reset(token)


def registered_rules() -> dict[str, RuleInfo]:
    return dict(_RULES)


def _package(directory: Path) -> str:
    """rules/ is imported as one package with a name unique to its path, so rule files can import
    each other with relative imports (`from .law import regime`) and a test folder never clashes."""
    name = "_boarding_pass_rules_" + hashlib.sha1(str(directory.resolve()).encode()).hexdigest()[:12]
    if name not in sys.modules:
        spec = importlib.machinery.ModuleSpec(name, None, is_package=True)
        spec.submodule_search_locations = [str(directory)]
        package = importlib.util.module_from_spec(spec)
        sys.modules[name] = package
    return name


def load_rules(directory: str | Path = RULES_DIR) -> dict[str, RuleInfo]:
    """Import every rules/*.py (sorted) as a module of the rules package. A module already imported
    is not imported again, so calling this twice does not register duplicates."""
    directory = _resolve(directory)
    package = _package(directory)
    for path in sorted(directory.glob("*.py")):
        importlib.import_module(f"{package}.{path.stem}")
    return registered_rules()


def rules_module(name: str, directory: str | Path = RULES_DIR) -> ModuleType:
    """One module of the rules package (e.g. "families"), after load_rules()."""
    directory = _resolve(directory)
    load_rules(directory)
    return sys.modules[f"{_package(directory)}.{name}"]


# --- corpus section IDs -----------------------------------------------------------------------------

@cache
def _section_ids(path: Path) -> frozenset[str]:
    rows = duckdb.connect().execute("SELECT section_id FROM read_parquet(?)", [str(path)]).fetchall()
    return frozenset(r[0] for r in rows)


def check_cites(ids: Sequence[str], sections_path: Path = SECTIONS_PATH) -> list[str]:
    """The IDs that do not exist in the built corpus (in input order, no duplicates).
    Raises CorpusNotBuilt if sections.parquet is missing."""
    if not sections_path.exists():
        raise CorpusNotBuilt(f"corpus not built: {sections_path} is missing (run `boarding-pass corpus build`)")
    known = _section_ids(sections_path)
    return list(dict.fromkeys(i for i in ids if i not in known))
