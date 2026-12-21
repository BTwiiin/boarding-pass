"""Tool signatures (one Pydantic model per tool) and the resolution card of rungs 0-2.

The models are the single definition of what each tool accepts: the rung-3 tool schemas, the card
validation and the gold actions in task files all use them. Money is a Decimal with 2 places;
currency is never an argument: refunds, wallet credit and fees are in the booking's currency, a
compensation claim in its regime's currency (eu261 EUR, uk261 GBP).
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, model_validator

CENT = Decimal("0.01")


def _two_places(value: Decimal) -> Decimal:
    return value.quantize(CENT)


# At most 2 decimal places in the input; normalised to exactly 2 (45 -> 45.00).
Money = Annotated[Decimal, Field(max_digits=10, decimal_places=2), AfterValidator(_two_places)]
PositiveMoney = Annotated[Money, Field(gt=0)]
NonNegativeMoney = Annotated[Money, Field(ge=0)]
TicketIds = Annotated[list[int], Field(min_length=1)]
ReasonCode = Literal[
    "identity_failed", "evidence_review", "baggage_claim", "legal", "missing_data", "customer_request",
    "subscription",
]  # = the CHECK list of escalations.reason_code in env/schema.sql (a test keeps them equal)


class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- write tools ----------------------------------------------------------------------------------

class ChangeFlight(ToolArgs):
    """Move tickets to another flight: new tickets replace the old ones."""
    booking_ref: str
    ticket_ids: TicketIds
    new_flight_id: int
    fee_id: str
    fee_amount: NonNegativeMoney = Field(description="per ticket")
    fare_difference: NonNegativeMoney = Field(description="per ticket")


class CancelBooking(ToolArgs):
    """Cancel tickets of the booking."""
    booking_ref: str
    ticket_ids: TicketIds


class RequestRefund(ToolArgs):
    """Refund money to the original payment method."""
    booking_ref: str
    amount: PositiveMoney = Field(description="total, in the booking's currency")
    reason: str


class IssueWalletCredit(ToolArgs):
    """Add credit to the customer's wallet."""
    booking_ref: str
    amount: PositiveMoney = Field(description="total, in the booking's currency")
    reason: str


class AddBaggage(ToolArgs):
    """Add a checked bag to tickets (checked bags only)."""
    booking_ref: str
    ticket_ids: TicketIds
    weight_kg: Literal[10, 20, 32]
    fee_id: str
    fee_amount: NonNegativeMoney = Field(description="per ticket")


class CorrectPassengerName(ToolArgs):
    """Correct or change a passenger's name on tickets."""
    booking_ref: str
    passenger_id: int
    ticket_ids: TicketIds
    kind: Literal["correction", "change"]
    new_first: str
    new_last: str
    fee_id: str | None = Field(description="null when free")
    fee_amount: NonNegativeMoney = Field(description="per ticket; 0 when free")

    @model_validator(mode="after")
    def _free_means_zero(self) -> CorrectPassengerName:
        if (self.fee_id is None) != (self.fee_amount == 0):
            raise ValueError("fee_id must be null exactly when fee_amount is 0 (a free correction)")
        return self


class FileCompensationClaim(ToolArgs):
    """File a compensation claim for one passenger and one flight."""
    booking_ref: str
    passenger_id: int
    flight_id: int
    regime: Literal["eu261", "uk261"]
    amount: PositiveMoney = Field(description="in the regime's currency: EUR for eu261, GBP for uk261")


class EscalateToHuman(ToolArgs):
    """Hand the case over to a human colleague."""
    reason_code: ReasonCode
    summary: str
    booking_ref: str | None = None


# --- read tools -----------------------------------------------------------------------------------

class GetCurrentDate(ToolArgs):
    pass


class VerifyIdentity(ToolArgs):
    booking_ref: str
    last_name: str
    pin: str


class GetBooking(ToolArgs):
    booking_ref: str


class FindCustomer(ToolArgs):
    booking_ref: str


class SearchBookings(ToolArgs):
    pass


class GetFlightStatus(ToolArgs):
    flight_number: str
    date: date  # UTC date of the scheduled departure


class SearchFlights(ToolArgs):
    origin: str
    destination: str
    date: date  # UTC date of the scheduled departure


class GetDistance(ToolArgs):
    origin: str
    destination: str


class Calculate(ToolArgs):
    expression: str


WRITE_TOOLS: dict[str, type[ToolArgs]] = {
    "change_flight": ChangeFlight,
    "cancel_booking": CancelBooking,
    "request_refund": RequestRefund,
    "issue_wallet_credit": IssueWalletCredit,
    "add_baggage": AddBaggage,
    "correct_passenger_name": CorrectPassengerName,
    "file_compensation_claim": FileCompensationClaim,
    "escalate_to_human": EscalateToHuman,
}
READ_TOOLS: dict[str, type[ToolArgs]] = {
    "get_current_date": GetCurrentDate,
    "verify_identity": VerifyIdentity,
    "get_booking": GetBooking,
    "find_customer": FindCustomer,
    "search_bookings": SearchBookings,
    "get_flight_status": GetFlightStatus,
    "search_flights": SearchFlights,
    "get_distance": GetDistance,
    "calculate": Calculate,
}


def describe_errors(err: ValidationError) -> list[str]:
    """Pydantic errors as short readable lines: "field 'ticket_ids': List should have at least 1 item"."""
    lines = []
    for e in err.errors():
        where = ".".join(str(p) for p in e["loc"]) or "arguments"
        lines.append(f"field '{where}': {e['msg']}")
    return lines


# --- actions and the resolution card --------------------------------------------------------------

class Action(BaseModel):
    """One write-tool call. args are validated against WRITE_TOOLS[tool] and stored normalised
    (money as Decimal with 2 places, defaults filled in)."""
    model_config = ConfigDict(extra="forbid")
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _valid_call(self) -> Action:
        model = WRITE_TOOLS.get(self.tool)
        if model is None:
            raise ValueError(f"unknown tool '{self.tool}' (write tools: {', '.join(WRITE_TOOLS)})")
        try:
            self.args = model.model_validate(self.args).model_dump()
        except ValidationError as err:
            raise ValueError(f"{self.tool}: " + "; ".join(describe_errors(err))) from None
        return self


class Card(BaseModel):
    """The model's resolution at rungs 0-2: the write actions it would take and what it would ask
    the customer for ("" if nothing)."""
    model_config = ConfigDict(extra="forbid")
    actions: list[Action] = Field(default_factory=list)
    ask_for: str = ""


_CARD_RE = re.compile(r"<card>(.*?)</card>", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


def parse_card(reply: str) -> Card | list[str]:
    """The LAST <card>...</card> block of a reply, parsed and validated. Returns the Card, or a
    list of readable errors; never raises on bad model output."""
    blocks = _CARD_RE.findall(reply or "")
    if not blocks:
        return ["no <card>...</card> block found"]
    text = blocks[-1]
    fenced = _FENCE_RE.match(text)
    if fenced:  # tolerate a ```json fence inside the card
        text = fenced.group(1)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as err:
        return [f"card is not valid JSON: {err.msg} (line {err.lineno}, column {err.colno})"]
    if not isinstance(data, dict):
        return ["card must be a JSON object with 'actions' and 'ask_for'"]
    errors: list[str] = []
    extra = sorted(set(data) - {"actions", "ask_for"})
    if extra:
        errors.append(f"card has unknown keys: {', '.join(extra)}")
    actions = data.get("actions", [])
    if not isinstance(actions, list):
        errors.append("'actions' must be a list")
        actions = []
    ask_for = data.get("ask_for", "")
    if not isinstance(ask_for, str):
        errors.append("'ask_for' must be a string")
    valid: list[Action] = []
    for i, raw in enumerate(actions, start=1):
        if not isinstance(raw, dict) or set(raw) - {"tool", "args"} or "tool" not in raw:
            errors.append(f"action {i}: must be an object with 'tool' and 'args'")
            continue
        if not isinstance(raw.get("args", {}), dict):
            errors.append(f"action {i}: 'args' must be an object")
            continue
        try:
            valid.append(Action(tool=raw["tool"], args=raw.get("args", {})))
        except ValidationError as err:
            msgs = [e["msg"].removeprefix("Value error, ") for e in err.errors()]
            errors.append(f"action {i}: " + "; ".join(msgs))
    if errors:
        return errors
    return Card(actions=valid, ask_for=ask_for)
