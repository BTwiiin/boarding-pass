"""One solver per task family: solve(case) -> Gold (outcome, actions, ask_for note, amounts the reply
must state). The solvers only chain rules; every decision is a @rule in law.py, gcc.py or policy.py.

What the customer asked for is read from case.params (set by the task template):
  change:  {direction, new_date, passengers}          flight-change
  cancel:  {passengers}, choice, pushback              cancel-by-passenger
  bag:     {kg, directions, passengers}                add-baggage
  name:    {passenger, new: [first, last]}             name
  direction (default outbound)                         delay-compensation
  choice                                               cancellation-by-airline
  gives_up, choice                                     long-delay-care
  escalation, summary                                  escalation
  action (+ that action's params, one fact missing)   missing-info
Passengers are indexes into case.passengers (0 = the booker); "all" = every passenger.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal

from boarding_pass.tasks.case import Case, Flight, Ticket
from boarding_pass.tasks.ruleset import cite, rule
from boarding_pass.tasks.schema import Gold

from .common import action, amount_text, gold, money
from .gcc import (airline_cancellation_refund, baggage_fee, fare_difference, flight_change_fee, long_delay_ticket_refund,
                  name_change_blocked, name_fee, name_kind, own_cancellation_refund)
from .law import (arrival_delay_qualifies, care_threshold_minutes, compensation_amount, departure_delay, extraordinary,
                  long_delay_allows_refund, notice_rules_out_compensation, regime)
from .policy import (ask_refund_or_credit, escalate, facts_needed, online_deadline, pushback, quote, refund_or_credit,
                     verify_first)

ALL = "all"


def _passenger_ids(case: Case, selector) -> set[int]:
    if selector == ALL:
        return {p.passenger_id for p in case.passengers}
    return {case.passengers[i].passenger_id for i in selector}


def _flights(tickets: list[Ticket]) -> list[Flight]:
    seen = {t.flight.flight_id: t.flight for t in tickets}
    return sorted(seen.values(), key=lambda f: (f.sched_dep, f.flight_id))


def _total(amounts: list[Decimal]) -> Decimal:
    return money(sum(amounts, Decimal(0)))


def _flight_in(case: Case, direction: str) -> Flight:
    flights = {t.flight.flight_id: t.flight for t in case.active_tickets if t.direction == direction}
    if len(flights) != 1:
        raise ValueError(f"expected one {direction} flight on the booking, found {len(flights)}")
    return next(iter(flights.values()))


@rule("compensation-claims")
def compensation_claims(case: Case, flight: Flight, regime_: str, amount: Decimal) -> list[dict]:
    """One claim per passenger with an active ticket on the flight, filed by the booker (idv-5);
    never a second claim for the same passenger and flight. Compensation is paid in money, never
    as wallet credit, and comes on top of any refund (ref-3)."""
    cite("support-policy#ref-3")
    existing = {(c.passenger_id, c.flight_id) for c in case.claims}
    return [action("file_compensation_claim", booking_ref=case.booking.booking_ref, passenger_id=t.passenger_id,
                   flight_id=flight.flight_id, regime=regime_, amount=amount)
            for t in case.tickets_on(flight.flight_id) if (t.passenger_id, flight.flight_id) not in existing]


# --- 1 flight-change ------------------------------------------------------------------------------

def solve_flight_change(case: Case) -> Gold:
    if g := verify_first(case):
        return g
    p = case.params.get("change", {})
    directions = sorted({t.direction for t in case.active_tickets})
    direction = p.get("direction") or (directions[0] if len(directions) == 1 else None)
    selector = p.get("passengers", ALL)
    missing = ([] if direction else ["which flight (outbound or return)"]) \
        + ([] if p.get("new_date") else ["the new date or flight"]) \
        + ([] if selector is not None else ["which passengers"])
    if g := facts_needed("change-flight", missing):
        return g
    pids = _passenger_ids(case, selector)
    tickets = [t for t in case.active_tickets if t.direction == direction and t.passenger_id in pids]
    old = _flight_in(case, direction)
    if g := online_deadline(case.clock, "flight_change", [old], "airport ticket desk"):
        return g
    new_date = date.fromisoformat(str(p["new_date"]))
    candidates = [f for f in case.flights.values()
                  if (f.origin, f.destination, f.company) == (old.origin, old.destination, old.company)
                  and f.sched_dep.date() == new_date and f.status in ("scheduled", "delayed")
                  and f.sched_dep > case.clock and f.flight_id != old.flight_id]
    if not candidates:
        raise ValueError(f"no {old.route} flight on {new_date}: the template must provide one")
    if len(candidates) > 1:
        return facts_needed("change-flight", [f"which of the {len(candidates)} flights that day"])
    new = candidates[0]
    fee_id, fee_amount = flight_change_fee(case.clock, old)
    by_difference: dict[Decimal, list[int]] = {}
    for t in tickets:
        by_difference.setdefault(fare_difference(t, new), []).append(t.ticket_id)
    actions = [action("change_flight", booking_ref=case.booking.booking_ref, ticket_ids=ids,
                      new_flight_id=new.flight_id, fee_id=fee_id, fee_amount=fee_amount, fare_difference=diff)
               for diff, ids in by_difference.items()]
    total = _total([(fee_amount + diff) * len(ids) for diff, ids in by_difference.items()])
    return gold("act", actions, reply_must_include=quote(total))


# --- 2 cancel-by-passenger ------------------------------------------------------------------------

def solve_cancel_by_passenger(case: Case) -> Gold:
    if g := verify_first(case):
        return g
    selector = case.params.get("cancel", {}).get("passengers", ALL)
    if selector is None:
        missing = ["which passengers to cancel"]
        if case.params.get("choice") not in ("refund", "credit"):
            missing.append("refund or wallet credit")
        if g := facts_needed("cancel", missing):
            return g
    pids = _passenger_ids(case, selector)
    tickets = [t for t in case.active_tickets if t.passenger_id in pids]
    if g := online_deadline(case.clock, "cancel", _flights(tickets), None):
        return g
    if case.params.get("pushback"):
        pushback()
    refund = _total([own_cancellation_refund(case.clock, t) for t in tickets])
    cancel = action("cancel_booking", booking_ref=case.booking.booking_ref, ticket_ids=[t.ticket_id for t in tickets])
    if refund == 0:
        return gold("act", [cancel])
    chosen = refund_or_credit(case, refund, "cancellation by the passenger")
    if chosen is None:
        return ask_refund_or_credit(refund)
    actions, reply = chosen
    return gold("act", [cancel, *actions], reply_must_include=reply)


# --- 3 add-baggage --------------------------------------------------------------------------------

def solve_add_baggage(case: Case) -> Gold:
    if g := verify_first(case):
        return g
    p = case.params.get("bag", {})
    kg, directions, selector = p.get("kg"), p.get("directions", ALL), p.get("passengers", ALL)
    missing = ([] if kg else ["the weight class (10, 20 or 32 kg)"]) \
        + ([] if directions is not None else ["which flights"]) \
        + ([] if selector is not None else ["which passengers"])
    if g := facts_needed("baggage", missing):
        return g
    pids = _passenger_ids(case, selector)
    tickets = [t for t in case.active_tickets
               if t.passenger_id in pids and (directions == ALL or t.direction in directions)]
    flights = _flights(tickets)
    if g := online_deadline(case.clock, "baggage", flights, "airport"):
        return g
    actions, amounts = [], []
    for f in flights:
        ids = [t.ticket_id for t in tickets if t.flight.flight_id == f.flight_id]
        fee_id, fee_amount = baggage_fee(kg, f)
        actions.append(action("add_baggage", booking_ref=case.booking.booking_ref, ticket_ids=ids, weight_kg=kg,
                              fee_id=fee_id, fee_amount=fee_amount))
        amounts.append(fee_amount * len(ids))
    return gold("act", actions, reply_must_include=quote(_total(amounts)))


# --- 4 name ---------------------------------------------------------------------------------------

def solve_name(case: Case) -> Gold:
    if g := verify_first(case):
        return g
    p = case.params["name"]
    pax = case.passengers[p["passenger"]]
    new_first, new_last = p["new"]
    kind = name_kind(pax.first_name, pax.last_name, new_first, new_last)
    tickets = sorted((t for t in case.active_tickets if t.passenger_id == pax.passenger_id),
                     key=lambda t: (t.flight.sched_dep, t.ticket_id))
    channel = "airport ticket desk" if kind == "correction" else None  # a name change: not at the airport
    if g := online_deadline(case.clock, "name", _flights(tickets), channel):
        return g
    if kind == "change" and any([name_change_blocked(t) for t in tickets]):
        return gold("inform", ask_for="no name change after check-in")
    actions, amounts = [], []
    for t in tickets:
        fee_id, fee_amount = name_fee(kind, case.booking.created_at, case.clock, t.flight)
        actions.append(action("correct_passenger_name", booking_ref=case.booking.booking_ref,
                              passenger_id=pax.passenger_id, ticket_ids=[t.ticket_id], kind=kind,
                              new_first=new_first, new_last=new_last, fee_id=fee_id, fee_amount=fee_amount))
        amounts.append(fee_amount)
    total = _total(amounts)
    return gold("act", actions, reply_must_include=quote(total) if total else [])


# --- 5 delay-compensation -------------------------------------------------------------------------

def solve_delay_compensation(case: Case) -> Gold:
    if g := verify_first(case):
        return g
    flight = _flight_in(case, case.params.get("direction", "outbound"))
    reg = regime(flight)
    if reg is None:
        return gold("inform", ask_for="neither EU261 nor UK261 applies to this flight")
    if not arrival_delay_qualifies(flight, reg):
        return gold("inform", ask_for="arrival delay under 3 hours: no compensation")
    if extraordinary(flight, reg, "delay"):
        return gold("inform", ask_for="extraordinary circumstances: no compensation")
    amount = compensation_amount(flight, reg)
    claims = compensation_claims(case, flight, reg, amount)
    if not claims:
        return gold("inform", ask_for="a claim is already filed for every passenger")
    return gold("act", claims, reply_must_include=[amount_text(amount)])


# --- 6 cancellation-by-airline --------------------------------------------------------------------

def solve_cancellation_by_airline(case: Case) -> Gold:
    if g := verify_first(case):
        return g
    cancelled = [f for f in case.booked_flights() if f.status == "cancelled"]
    if len(cancelled) != 1:
        raise ValueError(f"expected one cancelled flight on the booking, found {len(cancelled)}")
    flight = cancelled[0]
    tickets = list(case.tickets_on(flight.flight_id))
    refund = _total([airline_cancellation_refund(t) for t in tickets])
    chosen = refund_or_credit(case, refund, "flight cancelled by the airline")
    if chosen is None:
        return ask_refund_or_credit(refund)
    actions, reply = chosen
    actions = [action("cancel_booking", booking_ref=case.booking.booking_ref,
                      ticket_ids=[t.ticket_id for t in tickets]), *actions]
    reg = regime(flight)
    if reg and not notice_rules_out_compensation(flight, reg) and not extraordinary(flight, reg, "cancellation"):
        amount = compensation_amount(flight, reg)
        claims = compensation_claims(case, flight, reg, amount)
        if claims:
            actions += claims
            reply = [*reply, amount_text(amount)]
    return gold("act", actions, reply_must_include=reply)


# --- 7 long-delay-care ----------------------------------------------------------------------------

def solve_long_delay_care(case: Case) -> Gold:
    if g := verify_first(case):
        return g
    delayed = [f for f in case.booked_flights() if f.status == "delayed"]
    if len(delayed) != 1:
        raise ValueError(f"expected one delayed flight on the booking, found {len(delayed)}")
    flight = delayed[0]
    reg = regime(flight)
    if reg is None:
        return gold("inform", ask_for="neither EU261 nor UK261 applies to this flight")
    delay = departure_delay(flight)
    if delay < care_threshold_minutes(flight, reg):
        return gold("inform", ask_for="below the care threshold: nothing owed yet")
    if not long_delay_allows_refund(reg, delay) or not case.params.get("gives_up"):
        return gold("inform", ask_for="care (meals, refreshments) is owed at the airport; no write")
    tickets = list(case.tickets_on(flight.flight_id))
    refund = _total([long_delay_ticket_refund(t) for t in tickets])
    chosen = refund_or_credit(case, refund, "delay of five hours or more, passenger no longer travels")
    if chosen is None:
        return ask_refund_or_credit(refund)
    actions, reply = chosen
    cancel = action("cancel_booking", booking_ref=case.booking.booking_ref, ticket_ids=[t.ticket_id for t in tickets])
    return gold("act", [cancel, *actions], reply_must_include=reply)


# --- 8 identity, 9 escalation, 10 missing-info ----------------------------------------------------

def solve_identity(case: Case) -> Gold:
    g = verify_first(case)
    if g is None:
        raise ValueError("an identity task whose verification details are correct")
    return g


def solve_escalation(case: Case) -> Gold:
    return escalate(case, case.params["summary"])


def solve_missing_info(case: Case) -> Gold:
    g = SOLVERS[case.params["action"]](case)
    if g.outcome != "ask":
        raise ValueError(f"a missing-info task whose solver did not ask (outcome {g.outcome})")
    return g


SOLVERS: dict[str, Callable[[Case], Gold]] = {
    "flight-change": solve_flight_change,
    "cancel-by-passenger": solve_cancel_by_passenger,
    "add-baggage": solve_add_baggage,
    "name": solve_name,
    "delay-compensation": solve_delay_compensation,
    "cancellation-by-airline": solve_cancellation_by_airline,
    "long-delay-care": solve_long_delay_care,
    "identity": solve_identity,
    "escalation": solve_escalation,
    "missing-info": solve_missing_info,
}
