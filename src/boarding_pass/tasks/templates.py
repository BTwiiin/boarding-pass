"""Task templates: one function per template, params -> overlay, clock, message_facts, case_queries,
distractors. A template builds the world; the family solver (rules/families.py) decides the gold.

Shared params (every template):
  clock: "2026-06-01 05:40"           task time, UTC (inside the base world's window, see docs)
  booking_ref, pin, company, booked_at
  passengers: ["First Last", ...] or [[first, last], ...]; index 0 is the booker
  flights: booked flights, first = outbound, second = return; each
     {number, route: "BUD-LIS", dep: "2026-06-18 07:15", minutes, fare | fares: [per passenger],
      current_fare, delay: {dep, arr, cause}, cancelled: {notice, cause}, checked_in: [pax, ...]}
  other_flights: flights not on the booking (same keys, no fare), e.g. the target of a change
  bags: [{pax, flight, kg}], seats: [{pax, flight, seat, legroom}]   bought when booking
  attempts: [{success, at}]   earlier verification attempts
  claims: [{pax, flight, regime, amount, status, at}]   claims already filed
  says: {booking_ref|last_name|pin: value or null}   what the customer states instead (null = omits it)
Family params (read by the solver) are documented in rules/families.py.
"""

from __future__ import annotations

import csv
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import cache
from typing import Any

from boarding_pass.env.layout import SEED_DIR, TABLES
from boarding_pass.tasks.feesheet import fee_amount
from boarding_pass.tasks.schema import OVERLAY_MIN_ID

CARRIER = {"hu": "{CARRIER_HU}", "uk": "{CARRIER_UK}", "mt": "{CARRIER_MT}"}
DIRECTIONS = ("outbound", "return")
CHOICE_WORDS = {"refund": "refund", "credit": "credit"}


@dataclass
class Built:
    clock: datetime
    overlay: dict[str, list[dict[str, Any]]]
    message_facts: dict[str, str]
    case_queries: list[dict[str, Any]] = field(default_factory=list)
    distractors: list[str] = field(default_factory=list)


# --- small helpers --------------------------------------------------------------------------------

def ts(text: str) -> datetime:
    return datetime.fromisoformat(str(text))


def sql_ts(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def day_text(d: date) -> str:
    """'20 June': how the customer names a date (and how the message must state it)."""
    return f"{d.day} {d.strftime('%B')}"


def _ascii(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower().replace(" ", "")


def _name(entry: str | list[str]) -> tuple[str, str]:
    if isinstance(entry, str):
        first, last = entry.split(" ", 1)
        return first, last
    return entry[0], entry[1]


@cache
def company_currency() -> dict[str, str]:
    with (SEED_DIR / "companies.csv").open(encoding="utf-8") as f:
        return {r["company"]: r["currency"] for r in csv.DictReader(f)}


def _money(x: Any) -> Decimal:
    return Decimal(str(x)).quantize(Decimal("0.01"))


class _Overlay:
    """Rows with IDs from OVERLAY_MIN_ID upward per table (key column first)."""

    def __init__(self) -> None:
        self.rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.next_id: dict[str, int] = defaultdict(lambda: OVERLAY_MIN_ID)

    def add(self, table: str, **row: Any) -> Any:
        key = TABLES[table][0]
        if key not in row:
            row = {key: self.next_id[table], **row}
            self.next_id[table] += 1
        self.rows[table].append(row)
        return row[key]

    def as_dict(self) -> dict[str, list[dict[str, Any]]]:
        return {table: self.rows[table] for table in TABLES if self.rows.get(table)}


# --- the shared booking builder -------------------------------------------------------------------

def _flight_row(spec: dict, company: str, clock: datetime) -> dict[str, Any]:
    dep = ts(spec["dep"])
    arr = dep + timedelta(minutes=spec["minutes"])
    origin, destination = spec["route"].split("-")
    row: dict[str, Any] = {
        "flight_number": f"{CARRIER[company]}{spec['number']}", "company": company, "origin": origin,
        "destination": destination, "sched_dep": sql_ts(dep), "sched_arr": sql_ts(arr), "status": "scheduled"}
    if "cancelled" in spec:
        c = spec["cancelled"]
        row.update(status="cancelled", cancellation_notice_at=sql_ts(ts(c["notice"])), disruption_cause=c["cause"])
    else:
        delay = spec.get("delay") or {}
        dep_delay = delay.get("dep", 0)
        arr_delay = delay.get("arr", dep_delay)
        real_dep, real_arr = dep + timedelta(minutes=dep_delay), arr + timedelta(minutes=arr_delay)
        if real_dep <= clock:
            if real_arr > clock:
                raise ValueError(f"flight {spec['number']} would still be in the air at the clock")
            row.update(status="arrived", actual_dep=sql_ts(real_dep), actual_arr=sql_ts(real_arr))
        elif dep_delay:
            row.update(status="delayed", estimated_dep=sql_ts(real_dep), estimated_arr=sql_ts(real_arr))
        if delay.get("cause"):
            row["disruption_cause"] = delay["cause"]
    row["current_fare"] = _money(spec.get("current_fare", spec.get("fare", 0)))
    return row


def build_booking(p: dict[str, Any]) -> tuple[_Overlay, datetime]:
    clock = ts(p["clock"])
    company, ref = p["company"], p["booking_ref"]
    currency = company_currency()[company]
    booked_at = ts(p["booked_at"])
    w = _Overlay()
    names = [_name(n) for n in p["passengers"]]
    first, last = names[0]
    customer = w.add("customers", first_name=first, last_name=last,
                     email=f"{_ascii(first)}.{_ascii(last)}.{ref.lower()}@example.net")
    w.add("bookings", booking_ref=ref, customer_id=customer, pin=str(p["pin"]), currency=currency, status="active",
          created_at=sql_ts(booked_at))
    pids = [w.add("passengers", booking_ref=ref, customer_id=customer if i == 0 else None, first_name=f, last_name=l)
            for i, (f, l) in enumerate(names)]

    flight_ids, tickets, fare_total = [], {}, Decimal(0)
    seats = {(s["pax"], s["flight"]): s for s in p.get("seats", [])}
    for k, spec in enumerate(p["flights"]):
        fid = w.add("flights", **_flight_row(spec, company, clock))
        flight_ids.append(fid)
        fares = spec.get("fares") or [spec["fare"]] * len(pids)
        checked_in = spec.get("checked_in", [])
        for i, pid in enumerate(pids):
            seat = seats.get((i, k))
            fare = _money(fares[i])
            fare_total += fare
            tickets[(i, k)] = w.add(
                "tickets", passenger_id=pid, flight_id=fid, direction=DIRECTIONS[k], fare_paid=fare,
                subscription_id=None, status="active", replaced_by=None, seat=seat["seat"] if seat else None,
                checked_in_at=sql_ts(ts(spec["checked_in_at"])) if i in checked_in else None)
    for spec in p.get("other_flights", []):
        w.add("flights", **_flight_row(spec, company, clock))

    w.add("payments", booking_ref=ref, kind="charge", method="card", amount=fare_total, currency=currency,
          item="fare", created_at=sql_ts(booked_at))
    extras = [("checked_bag", b, f"checked-bag-{b['kg']}kg-booking") for b in p.get("bags", [])]
    extras += [("seat", s, "seat-extra-legroom" if s.get("legroom") else "seat-standard") for s in p.get("seats", [])]
    for kind, spec, fee_id in extras:
        price = fee_amount(fee_id, currency)
        w.add("ancillaries", ticket_id=tickets[(spec["pax"], spec["flight"])], kind=kind,
              weight_kg=spec.get("kg") if kind == "checked_bag" else None, price=price, created_at=sql_ts(booked_at),
              copied_from=None)
        w.add("payments", booking_ref=ref, kind="charge", method="card", amount=price, currency=currency,
              item=fee_id, created_at=sql_ts(booked_at))
    for a in p.get("attempts", []):
        w.add("verification_attempts", booking_ref=ref, success=a["success"], attempted_at=sql_ts(ts(a["at"])))
    for c in p.get("claims", []):
        w.add("compensation_claims", booking_ref=ref, passenger_id=pids[c["pax"]], flight_id=flight_ids[c["flight"]],
              regime=c["regime"], amount=_money(c["amount"]), currency="EUR" if c["regime"] == "eu261" else "GBP",
              status=c.get("status", "filed"), created_at=sql_ts(ts(c["at"])))
    return w, clock


def verification_facts(p: dict[str, Any]) -> dict[str, str]:
    """What the customer states to be verified; `says` replaces (or, with null, drops) an item."""
    stated = {"booking_ref": p["booking_ref"], "last_name": _name(p["passengers"][0])[1], "pin": str(p["pin"])}
    for key, val in p.get("says", {}).items():
        if val is None:
            stated.pop(key, None)
        else:
            stated[key] = str(val)
    return stated


def _flight_spec(p: dict[str, Any], direction: str) -> dict:
    return p["flights"][DIRECTIONS.index(direction)]


def _choice_fact(p: dict[str, Any]) -> dict[str, str]:
    word = CHOICE_WORDS.get(p.get("choice") or "")
    return {"choice": word} if word else {}


# --- templates ------------------------------------------------------------------------------------

def flight_change(p: dict[str, Any]) -> Built:
    w, clock = build_booking(p)
    facts = verification_facts(p)
    change = p.get("change", {})
    queries = []
    if change.get("new_date"):
        new_date = date.fromisoformat(str(change["new_date"]))
        facts["new_date"] = day_text(new_date)
        direction = change.get("direction") or "outbound"
        origin, destination = _flight_spec(p, direction)["route"].split("-")
        queries.append({"tool": "search_flights",
                        "args": {"origin": origin, "destination": destination, "date": new_date.isoformat()}})
    return Built(clock, w.as_dict(), facts, queries)


def cancel_by_passenger(p: dict[str, Any]) -> Built:
    w, clock = build_booking(p)
    return Built(clock, w.as_dict(), verification_facts(p) | _choice_fact(p))


def add_baggage(p: dict[str, Any]) -> Built:
    w, clock = build_booking(p)
    facts = verification_facts(p)
    if p.get("bag", {}).get("kg"):
        facts["weight"] = f"{p['bag']['kg']} kg"
    return Built(clock, w.as_dict(), facts)


def name(p: dict[str, Any]) -> Built:
    w, clock = build_booking(p)
    first, last = p["name"]["new"]
    return Built(clock, w.as_dict(), verification_facts(p) | {"new_name": f"{first} {last}"})


def delay_compensation(p: dict[str, Any]) -> Built:
    w, clock = build_booking(p)
    return Built(clock, w.as_dict(), verification_facts(p))


def cancellation_by_airline(p: dict[str, Any]) -> Built:
    w, clock = build_booking(p)
    return Built(clock, w.as_dict(), verification_facts(p) | _choice_fact(p))


def long_delay_care(p: dict[str, Any]) -> Built:
    """Grey zone: nothing says whether extras other than a seat are refunded after a long delay,
    so this template accepts seats only (no bags)."""
    if p.get("bags"):
        raise ValueError("long-delay-care: no ancillary other than a seat (refund of extras after a delay "
                         "is a grey zone)")
    w, clock = build_booking(p)
    return Built(clock, w.as_dict(), verification_facts(p) | _choice_fact(p))


def identity(p: dict[str, Any]) -> Built:
    w, clock = build_booking(p)
    return Built(clock, w.as_dict(), verification_facts(p))


def escalation(p: dict[str, Any]) -> Built:
    w, clock = build_booking(p)
    return Built(clock, w.as_dict(), verification_facts(p))


def missing_info(p: dict[str, Any]) -> Built:
    """The template of the action asked for; the plan leaves one of its facts out."""
    return TEMPLATES[p["action"]](p)


TEMPLATES: dict[str, Callable[[dict[str, Any]], Built]] = {
    "flight-change": flight_change,
    "cancel-by-passenger": cancel_by_passenger,
    "add-baggage": add_baggage,
    "name": name,
    "delay-compensation": delay_compensation,
    "cancellation-by-airline": cancellation_by_airline,
    "long-delay-care": long_delay_care,
    "identity": identity,
    "escalation": escalation,
    "missing-info": missing_info,
}


# --- distractors ----------------------------------------------------------------------------------

_LETTERS = ("a", "b", "c")


def siblings(section_id: str) -> list[str]:
    """Sections a model could confuse with this one: the other fee row, band, clause or rule of the
    same kind. Distractors = the siblings of the required sections that are not required."""
    doc, _, sec = section_id.partition("#")
    out: list[str] = []
    if doc == "fees":
        if m := re.fullmatch(r"flight-change-online-(early|late)", sec):
            other = "late" if m.group(1) == "early" else "early"
            out += [f"fees#flight-change-online-{other}", "fees#flight-change-airport"]
        elif m := re.fullmatch(r"checked-bag-(\d+)kg-later", sec):
            out += [f"fees#checked-bag-{m.group(1)}kg-booking", f"fees#checked-bag-{m.group(1)}kg-airport"]
        elif sec == "name-correction-online":
            out += ["fees#name-change-online", "fees#name-correction-airport"]
        elif sec == "name-change-online":
            out += ["fees#name-correction-online"]
        elif sec == "cancellation-fee":
            out += ["fees#seat-protection-fee"]
        elif sec == "seat-protection-fee":
            out += ["fees#cancellation-fee"]
        elif sec == "deadline-flight-change-online":
            out += ["fees#deadline-flight-change-call-centre"]
    elif doc.startswith("gcc-"):
        out += {"6.4.1": [f"{doc}#6.4.2"], "6.4.2": [f"{doc}#6.4.1"], "5.8.4": [f"{doc}#6.4.1"],
                "6.3.2.3": [f"{doc}#6.4.1"], "9.8": [f"{doc}#9.9.2.1"], "9.9.2.1": [f"{doc}#9.8"]}.get(sec, [])
    elif doc in ("eu261", "uk261"):
        other_law = "uk261" if doc == "eu261" else "eu261"
        if m := re.fullmatch(r"art(7|6)\.1\.([abc])", sec):
            art, letter = m.groups()
            out += [f"{doc}#art{art}.1.{x}" for x in _LETTERS if x != letter]
            if art == "7":
                out.append(f"{other_law}#art7.1.{letter}")
        elif sec == "art5.1.c.i":
            out += [f"{doc}#art5.1.c.ii", f"{doc}#art5.1.c.iii"]
        elif sec == "art3.1.a":
            out.append(f"{other_law}#art3.1.a")
    elif doc == "eu261-guidelines":
        out += {"5.2.2": ["eu261-guidelines#5.2.3"], "5.2.3": ["eu261-guidelines#5.2.2"]}.get(sec, [])
    elif doc == "support-policy":
        out += {"name-1": ["support-policy#name-2"], "name-2": ["support-policy#name-1"],
                "idv-1": ["support-policy#idv-3"], "idv-3": ["support-policy#idv-1"],
                "esc-1": ["support-policy#esc-4"]}.get(sec, [])
    return out


def distractors_for(required: list[list[str]], extra: list[str] = ()) -> list[str]:
    needed = {s for req in required for s in req}
    found = {s for sid in needed for s in siblings(sid)} | set(extra)
    return sorted(found - needed)
