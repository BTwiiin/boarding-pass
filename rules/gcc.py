"""Conditions of carriage and the fee sheet: refunds, fees, fare differences, names.

Amounts are per ticket (one passenger on one flight) unless a rule says otherwise.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from boarding_pass.tasks.case import Flight, Ticket
from boarding_pass.tasks.ruleset import cite, rule

from .common import cite_fact, cite_fee, cite_gcc, fee, gcc_alternatives, hours_before, levenshtein, money, value


def _seat_fees(ticket: Ticket) -> Decimal:
    return sum((a.price for a in ticket.ancillaries if a.kind == "seat"), Decimal(0))


def _other_fees(ticket: Ticket) -> Decimal:
    return sum((a.price for a in ticket.ancillaries if a.kind != "seat"), Decimal(0))


@rule("own-cancellation-refund")
def own_cancellation_refund(clock: datetime, ticket: Ticket) -> Decimal:
    """The passenger cancels. Up to the 14th day before departure (6.4.1): Total Fare minus the
    Cancellation Fee, seat fees never refunded (9.8). Within 14 days (6.4.2): Total Fare minus the
    Fees for Other Services and the Seat Protection Fee = fare minus Seat Protection Fee."""
    flight = ticket.flight
    co, cur = flight.company, flight.currency
    days = hours_before(clock, flight.sched_dep) / 24
    cite_gcc("gcc.total_fare", co)
    if days >= value("gcc.own_cancellation_days"):
        cite_gcc("gcc.own_cancellation_early", co)
        cite_fee("cancellation-fee")
        if _seat_fees(ticket):
            cite_gcc("gcc.seat_fee_not_refunded", co)
        refund = ticket.fare_paid + _other_fees(ticket) - fee("cancellation-fee", cur)
    else:
        cite_gcc("gcc.own_cancellation_late", co)
        cite_fee("seat-protection-fee")
        refund = ticket.fare_paid - fee("seat-protection-fee", cur)
    return money(max(refund, Decimal(0)))


@rule("airline-cancellation-refund")
def airline_cancellation_refund(ticket: Ticket) -> Decimal:
    """The airline cancelled the flight: the Total Fare of the cancelled flight's ticket, seat fee
    included (5.8.4 / 6.3.2.3, 9.9.2.1)."""
    co = ticket.flight.company
    gcc_alternatives("gcc.airline_cancellation_refund", co)
    cite_gcc("gcc.total_fare", co)
    if _seat_fees(ticket):
        cite_gcc("gcc.seat_fee_refunded", co)
    return money(ticket.fare_paid + _other_fees(ticket) + _seat_fees(ticket))


@rule("long-delay-ticket-refund")
def long_delay_ticket_refund(ticket: Ticket) -> Decimal:
    """Delay of 5 hours or more and the passenger gives up the trip: the fare (EU261 / UK261
    Art. 8(1)(a), cited by refund-on-long-delay) plus the seat fee (9.9.2.1). Whether other extras
    (checked bags...) are refunded after a delay the corpus does not say: a grey zone, so tasks of this
    kind never have them (templates.py refuses them) and this rule refuses them too."""
    if _other_fees(ticket):
        raise ValueError("long-delay refund with extras other than a seat: grey zone, not modelled")
    if _seat_fees(ticket):
        cite_gcc("gcc.seat_fee_refunded", ticket.flight.company)
    return money(ticket.fare_paid + _seat_fees(ticket))


@rule("flight-change-fee")
def flight_change_fee(clock: datetime, flight: Flight) -> tuple[str, Decimal]:
    """Service Fee row by the time left before the ORIGINAL flight: 3 days (72 h) or more -> early."""
    hours = hours_before(clock, flight.sched_dep)
    fee_id = ("flight-change-online-early" if hours >= value("fees.flight_change_early")
              else "flight-change-online-late")
    cite_fee(fee_id)
    return fee_id, fee(fee_id, flight.currency)


@rule("fare-difference")
def fare_difference(ticket: Ticket, new_flight: Flight) -> Decimal:
    """New fare minus the fare paid; a lower new fare is not refunded (6.4.3)."""
    if new_flight.company != ticket.flight.company:
        raise ValueError("a flight change stays with the operating company (one company per booking)")
    cite_gcc("gcc.fare_difference", ticket.flight.company)
    return money(max(new_flight.current_fare - ticket.fare_paid, Decimal(0)))


@rule("baggage-fee")
def baggage_fee(weight_kg: int, flight: Flight) -> tuple[str, Decimal]:
    """A checked bag added after booking, online: the '-later' row for its weight class."""
    fee_id = f"checked-bag-{weight_kg}kg-later"
    cite_fee(fee_id)
    return fee_id, fee(fee_id, flight.currency)


@rule("name-correction-or-change")
def name_kind(old_first: str, old_last: str, new_first: str, new_last: str) -> str:
    """'correction': same person, at most 3 characters differ in total, or first and last name
    swapped (name-1). Anything else is a 'change' (name-2). Letter case is not a difference."""
    of, ol, nf, nl = (s.strip().casefold() for s in (old_first, old_last, new_first, new_last))
    edits = levenshtein(of, nf) + levenshtein(ol, nl)
    swapped = (of, ol) == (nl, nf)
    if swapped or edits <= value("policy.name_correction_max_edits"):
        cite_fact("policy.name_correction_max_edits")
        return "correction"
    cite("support-policy#name-2")
    return "change"


@rule("name-fee")
def name_fee(kind: str, booked_at: datetime, clock: datetime, flight: Flight) -> tuple[str | None, Decimal]:
    """A correction is free within 2 hours of booking (GCC 4.1.3), then the online correction fee;
    a change always costs the online name-change fee."""
    if kind == "correction":
        cite_gcc("gcc.free_name_correction", flight.company)
        if hours_before(booked_at, clock) <= value("gcc.free_name_correction"):
            return None, money(0)
        fee_id = "name-correction-online"
    else:
        fee_id = "name-change-online"
    cite_fee(fee_id)
    return fee_id, fee(fee_id, flight.currency)


@rule("name-change-after-check-in")
def name_change_blocked(ticket: Ticket) -> bool:
    """A name change is not possible once the passenger has checked in for that flight (name-4)."""
    if ticket.checked_in_at is None:
        return False
    cite("support-policy#name-4")
    return True


def total(amounts: list[Decimal]) -> Decimal:
    return money(sum(amounts, Decimal(0)))

