"""Helpers shared by the rule files. No rule lives here.

- fact(path) / value(path): read rules/facts.yaml ("law.eu261.compensation.short").
- cite_fact(...) / cite_gcc(...): cite a fact's sections from inside a rule body.
- fee(...): an amount from the fee sheet, which is the only source of fee amounts.
- money(), hours_before(), minutes_between(), levenshtein(): small pure helpers.
"""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from boarding_pass.tasks.feesheet import fee_amount
from boarding_pass.tasks.ruleset import cite, load_facts
from boarding_pass.tasks.schema import Gold

FACTS = load_facts()
CENT = Decimal("0.01")


def fact(path: str) -> dict[str, Any]:
    node: Any = FACTS
    for part in path.split("."):
        node = node[part]
    return node


def value(path: str) -> Any:
    return fact(path)["value"]


def cites_of(node: dict[str, Any]) -> list[str]:
    c = node["cite"]
    return [c] if isinstance(c, str) else list(c)


def cite_fact(path_or_node: str | dict[str, Any], company: str | None = None) -> None:
    """Each section a fact cites becomes its own requirement. With company, GCC cites of the other
    operating companies are skipped."""
    node = fact(path_or_node) if isinstance(path_or_node, str) else path_or_node
    for section in cites_of(node):
        if company is None or not section.startswith("gcc-") or section.startswith(f"gcc-{company}#"):
            cite(section)


def cite_gcc(path: str, company: str) -> None:
    """Cite only the operating company's clause(s) of a company-specific GCC fact."""
    mine = [c for c in cites_of(fact(path)) if c.startswith(f"gcc-{company}#")]
    if not mine:
        raise KeyError(f"fact {path} has no cite for gcc-{company}")
    for section in mine:
        cite(section)


def gcc_alternatives(path: str, company: str) -> None:
    """The operating company's clauses of a fact as ONE requirement: any of them will do."""
    mine = [c for c in cites_of(fact(path)) if c.startswith(f"gcc-{company}#")]
    cite(*mine)


def fee(fee_id: str, currency: str) -> Decimal:
    return fee_amount(fee_id, currency)


def cite_fee(fee_id: str) -> None:
    cite(f"fees#{fee_id}")


def money(x: Decimal | int | str) -> Decimal:
    """Round half up to the cent."""
    return Decimal(str(x)).quantize(CENT, rounding=ROUND_HALF_UP)


def amount_text(x: Decimal) -> str:
    return f"{money(x):.2f}"


def hours_before(clock: datetime, moment: datetime) -> float:
    return (moment - clock).total_seconds() / 3600


def minutes_between(start: datetime, end: datetime) -> int:
    return int((end - start).total_seconds() // 60)


def levenshtein(a: str, b: str) -> int:
    """Characters added, removed or replaced to turn a into b."""
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        cur = [i]
        for j, cb in enumerate(b, start=1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def gold(outcome: str, actions: list[dict] | None = None, ask_for: str = "",
         reply_must_include: list[str] | None = None) -> Gold:
    """A Gold without rules: generate fills gold.rules from the trace."""
    return Gold(outcome=outcome, actions=actions or [], ask_for=ask_for,
                reply_must_include=reply_must_include or [])


def action(tool: str, **args: Any) -> dict[str, Any]:
    return {"tool": tool, "args": args}
