"""A typed, read-only view of one task's world for the rules (grader side).

Case.from_task(task) loads a fresh task world (base + overlay) and reads the booking named in
task.params["booking_ref"] (or, failing that, in the message facts) together with everything the
rules need. Rules never touch SQL; they read this view. It is never shown to the agent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

import duckdb

from boarding_pass.tasks.schema import Task
from boarding_pass.tasks.store import load_task_world
from boarding_pass.tools.read import great_circle_km


@dataclass(frozen=True)
class Airport:
    iata: str
    city: str
    country: str
    lat: float
    lon: float


@dataclass(frozen=True)
class Flight:
    flight_id: int
    flight_number: str
    company: str
    currency: str  # the operating company's currency
    gcc_doc_id: str  # the operating company's GCC
    origin: Airport
    destination: Airport
    sched_dep: datetime
    sched_arr: datetime
    status: str
    actual_dep: datetime | None
    actual_arr: datetime | None
    estimated_dep: datetime | None
    estimated_arr: datetime | None
    cancellation_notice_at: datetime | None
    disruption_cause: str | None
    current_fare: Decimal

    @property
    def distance_km(self) -> int:
        """The same great-circle distance get_distance returns."""
        o, d = self.origin, self.destination
        return great_circle_km(o.lat, o.lon, d.lat, d.lon)

    @property
    def route(self) -> str:
        return f"{self.origin.iata}-{self.destination.iata}"


@dataclass(frozen=True)
class Customer:
    customer_id: int
    first_name: str
    last_name: str
    email: str


@dataclass(frozen=True)
class Booking:
    booking_ref: str
    customer_id: int
    pin: str
    currency: str
    status: str
    created_at: datetime


@dataclass(frozen=True)
class Passenger:
    passenger_id: int
    first_name: str
    last_name: str
    is_booker: bool


@dataclass(frozen=True)
class Ancillary:
    ancillary_id: int
    ticket_id: int
    kind: str
    weight_kg: int | None
    price: Decimal
    created_at: datetime
    copied_from: int | None


@dataclass(frozen=True)
class Ticket:
    ticket_id: int
    passenger_id: int
    flight: Flight
    direction: str
    fare_paid: Decimal
    subscription_id: int | None
    status: str
    replaced_by: int | None
    seat: str | None
    checked_in_at: datetime | None
    ancillaries: tuple[Ancillary, ...] = ()


@dataclass(frozen=True)
class Payment:
    payment_id: int
    kind: str
    method: str
    amount: Decimal
    currency: str
    item: str
    created_at: datetime


@dataclass(frozen=True)
class Claim:
    claim_id: int
    passenger_id: int
    flight_id: int
    regime: str
    amount: Decimal
    currency: str
    status: str
    created_at: datetime


@dataclass(frozen=True)
class WalletTx:
    wallet_tx_id: int
    amount: Decimal
    currency: str
    reason: str
    booking_ref: str | None
    created_at: datetime
    expires_at: datetime | None


@dataclass(frozen=True)
class Attempt:
    attempt_id: int
    success: bool
    attempted_at: datetime


@dataclass(frozen=True)
class Case:
    clock: datetime
    params: dict[str, Any]
    message_facts: dict[str, str]
    booking: Booking | None
    booker: Customer | None
    passengers: tuple[Passenger, ...] = ()
    tickets: tuple[Ticket, ...] = ()  # all tickets of the booking, any status
    payments: tuple[Payment, ...] = ()
    claims: tuple[Claim, ...] = ()
    wallet: tuple[WalletTx, ...] = ()  # the booker's wallet transactions
    attempts: tuple[Attempt, ...] = ()  # verification attempts on the booking, oldest first
    flights: dict[int, Flight] = field(default_factory=dict)  # every flight in the world

    # --- construction -----------------------------------------------------------------------------

    @classmethod
    def from_task(cls, task: Task) -> Case:
        ref = task.params.get("booking_ref") or task.message_facts.get("booking_ref")
        return cls.load(load_task_world(task), ref, task.clock, task.params, task.message_facts)

    @classmethod
    def load(cls, con: duckdb.DuckDBPyConnection, booking_ref: str | None, clock: datetime,
             params: dict[str, Any] | None = None, message_facts: dict[str, str] | None = None) -> Case:
        def rows(sql: str, args: list | None = None) -> list[dict]:
            cur = con.execute(sql, args or [])
            names = [d[0] for d in cur.description]
            return [dict(zip(names, r)) for r in cur.fetchall()]

        airports = {r["iata"]: Airport(**r) for r in rows("SELECT * FROM airports")}
        flights = {}
        for r in rows("SELECT f.*, c.currency, c.gcc_doc_id FROM flights f JOIN companies c USING (company) "
                      "ORDER BY flight_id"):
            r["origin"], r["destination"] = airports[r["origin"]], airports[r["destination"]]
            flights[r["flight_id"]] = Flight(**r)
        base = dict(clock=clock, params=dict(params or {}), message_facts=dict(message_facts or {}),
                    flights=flights)
        found = rows("SELECT * FROM bookings WHERE booking_ref = ?", [booking_ref]) if booking_ref else []
        if not found:
            return cls(booking=None, booker=None, **base)
        booking = Booking(**found[0])
        booker = Customer(**rows("SELECT * FROM customers WHERE customer_id = ?", [booking.customer_id])[0])
        passengers = tuple(
            Passenger(r["passenger_id"], r["first_name"], r["last_name"], r["customer_id"] is not None)
            for r in rows("SELECT * FROM passengers WHERE booking_ref = ? ORDER BY passenger_id", [booking_ref]))
        pids = [p.passenger_id for p in passengers]
        anc: dict[int, list[Ancillary]] = {}
        for r in rows("SELECT a.* FROM ancillaries a JOIN tickets t USING (ticket_id) "
                      "WHERE t.passenger_id IN (SELECT unnest(?)) ORDER BY ancillary_id", [pids]):
            anc.setdefault(r["ticket_id"], []).append(Ancillary(**r))
        tickets = []
        for r in rows("SELECT * FROM tickets WHERE passenger_id IN (SELECT unnest(?)) ORDER BY ticket_id", [pids]):
            r["flight"] = flights[r.pop("flight_id")]
            tickets.append(Ticket(**r, ancillaries=tuple(anc.get(r["ticket_id"], []))))
        payments = tuple(Payment(**{k: v for k, v in r.items() if k != "booking_ref"}) for r in rows(
            "SELECT * FROM payments WHERE booking_ref = ? ORDER BY payment_id", [booking_ref]))
        claims = tuple(Claim(**{k: v for k, v in r.items() if k != "booking_ref"}) for r in rows(
            "SELECT * FROM compensation_claims WHERE booking_ref = ? ORDER BY claim_id", [booking_ref]))
        wallet = tuple(WalletTx(**{k: v for k, v in r.items() if k != "customer_id"}) for r in rows(
            "SELECT * FROM wallet_transactions WHERE customer_id = ? ORDER BY created_at, wallet_tx_id",
            [booker.customer_id]))
        attempts = tuple(Attempt(r["attempt_id"], r["success"], r["attempted_at"]) for r in rows(
            "SELECT * FROM verification_attempts WHERE booking_ref = ? ORDER BY attempted_at, attempt_id",
            [booking_ref]))
        return cls(booking=booking, booker=booker, passengers=passengers, tickets=tuple(tickets),
                   payments=payments, claims=claims, wallet=wallet, attempts=attempts, **base)

    # --- lookups ----------------------------------------------------------------------------------

    def passenger(self, passenger_id: int) -> Passenger:
        return next(p for p in self.passengers if p.passenger_id == passenger_id)

    @property
    def active_tickets(self) -> tuple[Ticket, ...]:
        return tuple(t for t in self.tickets if t.status == "active")

    def tickets_on(self, flight_id: int) -> tuple[Ticket, ...]:
        """Active tickets of this booking on one flight."""
        return tuple(t for t in self.active_tickets if t.flight.flight_id == flight_id)

    def booked_flights(self) -> list[Flight]:
        """Flights with an active ticket on this booking, by scheduled departure."""
        seen = {t.flight.flight_id: t.flight for t in self.active_tickets}
        return sorted(seen.values(), key=lambda f: (f.sched_dep, f.flight_id))

    def failed_attempts(self) -> int:
        """Failed verification attempts since the last successful one (what verify_identity reports)."""
        count = 0
        for a in self.attempts:
            count = 0 if a.success else count + 1
        return count
