"""Reader for the synthetic fee sheet (data/public/synthetic/fees.md).

Every Markdown table in the file is parsed into Fee rows. "–" (and an empty cell) becomes None;
amounts are Decimal. A duplicate id or an amount that is not a number is an error.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from functools import cache
from pathlib import Path

from boarding_pass.env.layout import REPO_ROOT

FEES_PATH = REPO_ROOT / "data" / "public" / "synthetic" / "fees.md"
COLUMNS = {"id": "id", "item": "item", "channel": "channel", "when": "when",
           "EUR (Hungary, Malta)": "eur", "GBP (UK)": "gbp", "notes": "notes"}
EMPTY = {"", "–", "-"}


class FeeSheetError(ValueError):
    pass


@dataclass(frozen=True)
class Fee:
    id: str
    item: str
    channel: str | None
    when: str | None
    eur: Decimal | None
    gbp: Decimal | None
    notes: str | None


def _amount(cell: str, where: str) -> Decimal | None:
    if cell in EMPTY:
        return None
    try:
        value = Decimal(cell)
    except InvalidOperation:
        raise FeeSheetError(f"{where}: amount {cell!r} is not a number") from None
    if not value.is_finite():
        raise FeeSheetError(f"{where}: amount {cell!r} is not a number")
    return value


def parse_fees(path: Path = FEES_PATH) -> dict[str, Fee]:
    fees: dict[str, Fee] = {}
    header: list[str] | None = None
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.lstrip().startswith("|"):
            header = None
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if header is None:
            header = cells
            unknown = [h for h in header if h not in COLUMNS]
            if unknown:
                raise FeeSheetError(f"{path.name}:{lineno}: unknown column(s) {unknown}")
            continue
        if all(set(c) <= set("-: ") for c in cells):  # the |---|---| separator
            continue
        if len(cells) != len(header):
            raise FeeSheetError(f"{path.name}:{lineno}: {len(cells)} cells, header has {len(header)}")
        row = {COLUMNS[h]: c for h, c in zip(header, cells)}
        where = f"{path.name}:{lineno} ({row.get('id')})"
        fee = Fee(
            id=row["id"], item=row["item"],
            channel=None if row.get("channel", "") in EMPTY else row["channel"],
            when=None if row.get("when", "") in EMPTY else row["when"],
            eur=_amount(row.get("eur", ""), where), gbp=_amount(row.get("gbp", ""), where),
            notes=None if row.get("notes", "") in EMPTY else row["notes"],
        )
        if fee.id in fees:
            raise FeeSheetError(f"{where}: duplicate fee id {fee.id!r}")
        fees[fee.id] = fee
    return fees


@cache
def fees() -> dict[str, Fee]:
    """All fee-sheet rows by id (parsed once)."""
    return parse_fees()


def fee_amount(fee_id: str, currency: str) -> Decimal:
    """The amount of a fee row in EUR or GBP; error for an unknown id or a row without an amount."""
    fee = fees().get(fee_id)
    if fee is None:
        raise KeyError(f"unknown fee id {fee_id!r}")
    if currency not in ("EUR", "GBP"):
        raise ValueError(f"currency must be EUR or GBP, not {currency!r}")
    amount = fee.eur if currency == "EUR" else fee.gbp
    if amount is None:
        raise ValueError(f"fee {fee_id!r} has no {currency} amount")
    return amount
