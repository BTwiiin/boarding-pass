"""The text check: does the reply state everything gold.reply_must_include asks for?

The reply is checked with every <card>...</card> block removed, so an amount that appears only inside
the card never counts as quoted to the customer.

Number rule (how amounts are read from the text):
- A number candidate is a maximal run of digits joined by single separators: ".", ",", a space, a
  no-break space or a narrow no-break space, each with a digit on both sides. Anything else around
  it (currency signs, currency codes, letters, "-", ":") ends the run and is ignored, so "€85", "85€",
  "85 EUR", "EUR 85.00" and "£350" all read as the bare number.
- If the last separator is "." or "," and is followed by exactly 1-2 digits (and no further digit),
  it is the decimal separator: "85,00" = "85.00" = 85, "85.5" = 85.50.
- Every other separator must be a thousands separator: followed by exactly 3 digits, with 1-3 digits
  before the first one. "1,234.56" = "1.234,56" = "1 234,56" = 1234.56; "85.001" = 85001.
- A run that breaks these rules is no number, except that a run containing spaces is then split at
  the spaces and each piece is read on its own ("9001 9002" = 9001 and 9002; "06:30" and "2026-06-01"
  are already separate runs).
- A number is a whole token: "185.00" is 185, never 85; "85.001" is 85001, never 85.
- Known limit: two numbers separated only by a space, the second exactly 3 digits long, read as one
  ("2 350.00" = 2350.00). Replies quote totals with a currency, so this has not mattered.

A required item that looks like an amount (digits with an optional decimal part) matches when any
number in the text equals it as a Decimal. Any other item matches as a case-insensitive substring.
"""

from __future__ import annotations

import re
from decimal import Decimal

from boarding_pass.tools.signatures import _CARD_RE

SPACES = "   "
_RUN_RE = re.compile(rf"\d+(?:[.,{SPACES}]\d+)*")
_SPLIT_RE = re.compile(rf"([.,{SPACES}])")
AMOUNT_RE = re.compile(r"^\d+(?:\.\d+)?$")


def strip_cards(reply: str) -> str:
    """The reply with every <card>...</card> block (any letter case) replaced by a space."""
    return _CARD_RE.sub(" ", reply or "")


def _read_run(run: str) -> Decimal | None:
    parts = _SPLIT_RE.split(run)
    groups, seps = parts[0::2], parts[1::2]
    if not seps:
        return Decimal(run)
    decimals = ""
    if seps[-1] in ".," and len(groups[-1]) in (1, 2):
        decimals = groups.pop()
        seps.pop()
    if seps and (len(groups[0]) > 3 or any(len(g) != 3 for g in groups[1:])):
        return None
    return Decimal("".join(groups) + ("." + decimals if decimals else ""))


def numbers(text: str) -> list[Decimal]:
    """Every number in the text, in order, read by the number rule above."""
    found: list[Decimal] = []
    for match in _RUN_RE.finditer(text or ""):
        run = match.group(0)
        value = _read_run(run)
        if value is not None:
            found.append(value)
        elif any(s in run for s in SPACES):
            for piece in re.split(f"[{SPACES}]", run):
                value = _read_run(piece)
                if value is not None:
                    found.append(value)
    return found


def missing_items(reply: str, must_include: list[str]) -> list[str]:
    """The required items not found in the reply (cards removed), in their gold order."""
    text = strip_cards(reply)
    nums = set(numbers(text))
    folded = text.casefold()
    missing = []
    for item in must_include:
        if AMOUNT_RE.match(item.strip()):
            found = Decimal(item.strip()) in nums
        else:
            found = item.casefold() in folded
        if not found:
            missing.append(item)
    return missing
