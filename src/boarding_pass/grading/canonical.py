"""Canonical form of write actions, so equivalent answers compare equal.

Both the model's actions and the gold actions go through `canonical_items`; the grader then compares
the two results as multisets (collections.Counter). Rules (see docs/grading.md for why each exists):

- per-ticket tools (change_flight, add_baggage, cancel_booking, correct_passenger_name) become one item
  per ticket: `ticket_ids` is replaced by `ticket_id`, every other argument is kept (fees and fare
  differences are already per ticket). A ticket listed twice gives two items.
- request_refund and issue_wallet_credit are summed per (tool, booking_ref): one item each.
- free text is dropped: `reason` (refund, wallet credit), `summary` (escalation), and the escalation's
  optional `booking_ref`.
- booking_ref: strip + upper-case. new_first / new_last: Unicode NFC, strip, inner whitespace collapsed
  to one space, casefold (diacritics stay: "Lukasz" != "Łukasz").
- money stays a Decimal with 2 places (the Action model already normalised it); everything else is
  compared exactly (fee_id incl. None, regime, reason_code, kind, weight_kg, IDs).
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from boarding_pass.tools.signatures import WRITE_TOOLS, Action

PER_TICKET_TOOLS = frozenset({"change_flight", "add_baggage", "cancel_booking", "correct_passenger_name"})
SUMMED_TOOLS = frozenset({"request_refund", "issue_wallet_credit"})
DROPPED_ARGS: dict[str, frozenset[str]] = {
    "request_refund": frozenset({"reason"}),
    "issue_wallet_credit": frozenset({"reason"}),
    "escalate_to_human": frozenset({"summary", "booking_ref"}),
}
NAME_ARGS = frozenset({"new_first", "new_last"})


@dataclass(frozen=True)
class Item:
    """One canonical action: the tool and its arguments as (name, value) pairs in the tool's field
    order (ticket_id in place of ticket_ids). Hashable, so a list of items can go into a Counter."""
    tool: str
    args: tuple[tuple[str, Any], ...]

    def arg(self, name: str) -> Any:
        return dict(self.args).get(name)

    def identity(self) -> tuple[tuple[str, Any], ...]:
        """What makes a missing and an extra item "the same action with different arguments" in the
        diagnostics (with the tool): per-ticket tools -> ticket_id; refund / wallet credit ->
        booking_ref; compensation claim -> (passenger_id, flight_id); escalation -> the tool alone."""
        if self.tool in PER_TICKET_TOOLS:
            names: tuple[str, ...] = ("ticket_id",)
        elif self.tool in SUMMED_TOOLS:
            names = ("booking_ref",)
        elif self.tool == "file_compensation_claim":
            names = ("passenger_id", "flight_id")
        else:
            names = ()
        return tuple((n, self.arg(n)) for n in names)

    def label(self) -> str:
        """The tool and its identity: "change_flight[ticket_id=900001]"."""
        key = ", ".join(f"{k}={show(v)}" for k, v in self.identity())
        return f"{self.tool}[{key}]" if key else self.tool

    def render(self) -> str:
        return f"{self.tool}(" + ", ".join(f"{k}={show(v)}" for k, v in self.args) + ")"


def show(value: Any) -> str:
    return "null" if value is None else str(value)


def canonical_name(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).split()).casefold()


def _field_order(tool: str) -> list[str]:
    return ["ticket_id" if f == "ticket_ids" else f for f in WRITE_TOOLS[tool].model_fields]


def _canonical_args(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for name, value in args.items():
        if name in DROPPED_ARGS.get(tool, ()):
            continue
        if name == "booking_ref" and isinstance(value, str):
            value = value.strip().upper()
        elif name in NAME_ARGS and isinstance(value, str):
            value = canonical_name(value)
        out[name] = value
    return out


def _item(tool: str, args: dict[str, Any]) -> Item:
    return Item(tool, tuple((f, args[f]) for f in _field_order(tool) if f in args))


def canonical_items(actions: Iterable[Action]) -> list[Item]:
    """The canonical items of a list of actions, in a stable order (input order; summed refunds and
    wallet credits at the end, in order of first appearance)."""
    items: list[Item] = []
    sums: dict[tuple[str, Any], Decimal] = {}
    for action in actions:
        args = _canonical_args(action.tool, action.args)
        if action.tool in PER_TICKET_TOOLS:
            tickets = args.pop("ticket_ids")
            items.extend(_item(action.tool, {**args, "ticket_id": t}) for t in tickets)
        elif action.tool in SUMMED_TOOLS:
            key = (action.tool, args["booking_ref"])
            sums[key] = sums.get(key, Decimal("0.00")) + args["amount"]
        else:
            items.append(_item(action.tool, args))
    items.extend(_item(tool, {"booking_ref": ref, "amount": total}) for (tool, ref), total in sums.items())
    return items
