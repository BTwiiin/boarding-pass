"""Reading the resolution card with format warnings.

`tools.signatures.parse_card` decides whether a card is valid (lenient on purpose). `read_card` returns
the same result plus warnings about the card's format, so we can count how often a model needs that
leniency. A warning never makes a card invalid.
"""

from __future__ import annotations

import json

from boarding_pass.tools.signatures import _CARD_RE, _FENCE_RE, Card, parse_card

# Warning code -> what it means. The codes are what Grade.format_warnings stores and the report counts.
WARNINGS: dict[str, str] = {
    "multiple_cards": "more than one <card> block (the last one counts)",
    "tag_case": "the card tag is not lower-case <card>...</card>",
    "fence": "a ``` fence inside the card",
    "missing_actions": "the card has no 'actions' key (read as [])",
    "missing_ask_for": "the card has no 'ask_for' key (read as \"\")",
}


def read_card(reply: str) -> tuple[Card | list[str], list[str]]:
    """parse_card(reply) plus the format warnings (codes from WARNINGS, in that order) of the card
    that counts, the last one. Key warnings need the card to be a JSON object; otherwise none."""
    result = parse_card(reply)
    blocks = list(_CARD_RE.finditer(reply or ""))
    if not blocks:
        return result, []
    warnings: list[str] = []
    if len(blocks) > 1:
        warnings.append("multiple_cards")
    last = blocks[-1]
    whole, body = last.group(0), last.group(1)
    if not (whole.startswith("<card>") and whole.endswith("</card>")):
        warnings.append("tag_case")
    fenced = _FENCE_RE.match(body)
    if fenced:
        warnings.append("fence")
        body = fenced.group(1)
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict):
        if "actions" not in data:
            warnings.append("missing_actions")
        if "ask_for" not in data:
            warnings.append("missing_ask_for")
    return result, warnings
