"""Read tools: what the agent (rung 3) and the case file (rungs 0-2) use to look at the world.

A Session holds one trial's DuckDB connection, the task clock (naive UTC) and the bookings verified
in this session. Every tool returns a JSON-serialisable dict; a refused or unknown call returns
{"error": "..."} and never raises. Output conventions: money as a string with 2 decimals next to a
`currency` field; times as ISO 8601 UTC ("2026-06-11T06:30Z"); NULL as null. The PIN is never
returned.

This module must not import env/law_areas.py (or env/seed.py, which does): the agent works out
which law applies from the documents, not from the tools.
"""

from __future__ import annotations

import ast
import math
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, DivisionByZero, InvalidOperation
from typing import Any

import duckdb
from pydantic import ValidationError

from boarding_pass.tools.signatures import READ_TOOLS, describe_errors

EARTH_RADIUS_KM = 6371.0
MAX_EXPRESSION = 500


def great_circle_km(lat1: float, lon1: float, lat2: float, lon2: float) -> int:
    """Great-circle distance (haversine, R = 6371.0 km), rounded half up to whole km. get_distance
    and the grader-side Case both use this one function."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    km = 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(h))
    return int(Decimal(repr(km)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def iso(value: datetime | date | None) -> str | None:
    """2026-06-11T06:30Z (seconds only when not zero); dates as 2026-06-11."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%dT%H:%M:%SZ" if value.second else "%Y-%m-%dT%H:%MZ")
    return value.isoformat()


def money(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:.2f}"


def _ref(booking_ref: str) -> str:
    return booking_ref.strip().upper()


class Session:
    def __init__(self, con: duckdb.DuckDBPyConnection, clock: datetime):
        if clock.tzinfo is not None:
            raise ValueError("clock must be naive UTC")
        self.con = con
        self.clock = clock
        self.verified: set[str] = set()

    # --- dispatch ---------------------------------------------------------------------------
    def call(self, tool: str, args: dict[str, Any] | None = None) -> dict:
        """Validate the arguments against READ_TOOLS and run the tool."""
        model = READ_TOOLS.get(tool)
        if model is None:
            return {"error": f"unknown tool '{tool}'"}
        try:
            parsed = model.model_validate(args or {})
        except ValidationError as err:
            return {"error": f"invalid arguments for {tool}: " + "; ".join(describe_errors(err))}
        try:
            return getattr(self, tool)(**parsed.model_dump())
        except duckdb.Error as err:  # never raise on a tool call
            return {"error": f"{tool} failed: {err}"}

    def _rows(self, sql: str, params: list | None = None) -> list[dict]:
        cur = self.con.execute(sql, params or [])
        names = [d[0] for d in cur.description]
        return [dict(zip(names, row)) for row in cur.fetchall()]

    def _need_verified(self, booking_ref: str) -> str | dict:
        ref = _ref(booking_ref)
        if ref not in self.verified:
            return {"error": f"booking {ref} is not verified in this conversation; call verify_identity first"}
        return ref

    # --- tools ------------------------------------------------------------------------------
    def get_current_date(self) -> dict:
        return {"now": iso(self.clock), "date": self.clock.date().isoformat(), "timezone": "UTC"}

    def verify_identity(self, booking_ref: str, last_name: str, pin: str) -> dict:
        ref = _ref(booking_ref)
        found = self._rows("""
            SELECT b.pin, c.last_name FROM bookings b JOIN customers c USING (customer_id)
            WHERE b.booking_ref = ?""", [ref])
        if not found:
            return {"verified": False, "failed_attempts": 0}
        ok = (found[0]["pin"] == pin.strip()
              and found[0]["last_name"].strip().casefold() == last_name.strip().casefold())
        self.con.execute("""
            INSERT INTO verification_attempts
            SELECT coalesce(max(attempt_id), 0) + 1, ?, ?, ? FROM verification_attempts""",
                         [ref, ok, self.clock])
        if ok:
            self.verified.add(ref)
        failed = 0  # failed attempts since the last successful one (rows already there count)
        for (success,) in self.con.execute(
                "SELECT success FROM verification_attempts WHERE booking_ref = ? "
                "ORDER BY attempted_at, attempt_id", [ref]).fetchall():
            failed = 0 if success else failed + 1
        return {"verified": ok, "failed_attempts": failed}

    def get_booking(self, booking_ref: str) -> dict:
        ref = self._need_verified(booking_ref)
        if isinstance(ref, dict):
            return ref
        booking = self._rows("SELECT booking_ref, status, currency, created_at, customer_id FROM bookings "
                             "WHERE booking_ref = ?", [ref])[0]
        cur = booking["currency"]
        passengers = self._rows("""
            SELECT p.passenger_id, p.first_name, p.last_name, p.customer_id IS NOT DISTINCT FROM ? AS is_booker
            FROM passengers p WHERE p.booking_ref = ? ORDER BY p.passenger_id""", [booking["customer_id"], ref])
        tickets = self._rows("""
            SELECT t.ticket_id, t.passenger_id, t.flight_id, f.flight_number, f.company, f.origin,
                   f.destination, f.sched_dep, f.sched_arr, t.direction, t.fare_paid, t.subscription_id,
                   t.status, t.replaced_by, t.seat, t.checked_in_at
            FROM tickets t JOIN passengers p USING (passenger_id) JOIN flights f USING (flight_id)
            WHERE p.booking_ref = ? ORDER BY t.ticket_id""", [ref])
        ancillaries = self._rows("""
            SELECT a.ancillary_id, a.ticket_id, a.kind, a.weight_kg, a.price, a.created_at, a.copied_from
            FROM ancillaries a JOIN tickets USING (ticket_id) JOIN passengers p USING (passenger_id)
            WHERE p.booking_ref = ? ORDER BY a.ancillary_id""", [ref])
        payments = self._rows("""
            SELECT payment_id, kind, method, amount, currency, item, created_at FROM payments
            WHERE booking_ref = ? ORDER BY payment_id""", [ref])
        claims = self._rows("""
            SELECT claim_id, passenger_id, flight_id, regime, amount, currency, status, created_at
            FROM compensation_claims WHERE booking_ref = ? ORDER BY claim_id""", [ref])
        return {
            "booking": {"booking_ref": ref, "status": booking["status"], "currency": cur,
                        "created_at": iso(booking["created_at"])},
            "passengers": [{**p, "is_booker": bool(p["is_booker"])} for p in passengers],
            "tickets": [{
                **{k: t[k] for k in ("ticket_id", "passenger_id", "flight_id", "flight_number", "company",
                                     "origin", "destination", "direction")},
                "sched_dep": iso(t["sched_dep"]), "sched_arr": iso(t["sched_arr"]),
                "fare_paid": money(t["fare_paid"]), "currency": cur,
                "subscription_id": t["subscription_id"], "status": t["status"],
                "replaced_by": t["replaced_by"], "seat": t["seat"], "checked_in_at": iso(t["checked_in_at"]),
            } for t in tickets],
            "ancillaries": [{**a, "price": money(a["price"]), "currency": cur, "created_at": iso(a["created_at"])}
                            for a in ancillaries],
            "payments": [{**p, "amount": money(p["amount"]), "created_at": iso(p["created_at"])}
                         for p in payments],
            "compensation_claims": [{**c, "amount": money(c["amount"]), "created_at": iso(c["created_at"])}
                                    for c in claims],
        }

    def find_customer(self, booking_ref: str) -> dict:
        ref = self._need_verified(booking_ref)
        if isinstance(ref, dict):
            return ref
        customer = self._rows("""
            SELECT c.customer_id, c.first_name, c.last_name, c.email FROM customers c
            JOIN bookings b USING (customer_id) WHERE b.booking_ref = ?""", [ref])[0]
        txs = self._rows("""
            SELECT wallet_tx_id, amount, currency, reason, booking_ref, created_at, expires_at
            FROM wallet_transactions WHERE customer_id = ? ORDER BY created_at, wallet_tx_id""",
                         [customer["customer_id"]])
        subs = self._rows("""
            SELECT subscription_id, plan_country, plan_type, start_date, end_date, first_month_fee,
                   monthly_fee, currency, status, auto_renew
            FROM subscriptions WHERE customer_id = ? ORDER BY subscription_id""", [customer["customer_id"]])
        return {
            "customer": customer,
            "wallet": self._wallet(txs),
            "subscriptions": [{**s, "start_date": iso(s["start_date"]), "end_date": iso(s["end_date"]),
                               "first_month_fee": money(s["first_month_fee"]),
                               "monthly_fee": money(s["monthly_fee"])} for s in subs],
        }

    def _wallet(self, txs: list[dict]) -> list[dict]:
        """Balance per currency at the clock. Spending uses the credits available at the time,
        earliest expiry first; what is left of credits not yet expired is the balance."""
        out = []
        for currency in sorted({t["currency"] for t in txs}):
            credits: list[list] = []  # [expires_at, remaining]
            for t in (t for t in txs if t["currency"] == currency and t["created_at"] <= self.clock):
                if t["amount"] > 0:
                    credits.append([t["expires_at"], t["amount"]])
                    continue
                need = -t["amount"]
                usable = sorted((c for c in credits if c[0] is None or c[0] > t["created_at"]),
                                key=lambda c: (c[0] is None, c[0]))
                for c in usable:
                    used = min(c[1], need)
                    c[1] -= used
                    need -= used
            balance = sum((c[1] for c in credits if c[0] is None or c[0] > self.clock), Decimal("0"))
            out.append({
                "currency": currency, "balance": money(balance),
                "transactions": [{"wallet_tx_id": t["wallet_tx_id"], "amount": money(t["amount"]),
                                  "reason": t["reason"], "booking_ref": t["booking_ref"],
                                  "created_at": iso(t["created_at"]), "expires_at": iso(t["expires_at"])}
                                 for t in txs if t["currency"] == currency],
            })
        return out

    def search_bookings(self) -> dict:
        if not self.verified:
            return {"error": "no booking is verified in this conversation; call verify_identity first"}
        rows = self._rows(f"""
            SELECT booking_ref, status FROM bookings
            WHERE customer_id IN (SELECT customer_id FROM bookings WHERE booking_ref IN
                                  ({", ".join("?" for _ in self.verified)}))
            ORDER BY booking_ref""", sorted(self.verified))
        return {"bookings": [r for r in rows if r["booking_ref"] not in self.verified],
                "note": "each booking must be verified separately before it can be read or changed"}

    def get_flight_status(self, flight_number: str, date: date) -> dict:
        rows = self._rows("""
            SELECT flight_id, flight_number, company, origin, destination, status, sched_dep, sched_arr,
                   actual_dep, actual_arr, estimated_dep, estimated_arr, cancellation_notice_at,
                   disruption_cause
            FROM flights WHERE upper(flight_number) = ? AND CAST(sched_dep AS DATE) = ?""",
                          [flight_number.strip().upper(), date])
        if not rows:
            return {"error": f"no flight {flight_number.strip()} scheduled to depart on {date.isoformat()} (UTC)"}
        f = rows[0]
        return {k: (iso(v) if isinstance(v, datetime) else v) for k, v in f.items()}

    def search_flights(self, origin: str, destination: str, date: date) -> dict:
        rows = self._rows("""
            SELECT f.flight_id, f.flight_number, f.company, f.origin, f.destination, f.status,
                   f.sched_dep, f.sched_arr, f.estimated_dep, f.estimated_arr, f.current_fare, c.currency
            FROM flights f JOIN companies c USING (company)
            WHERE f.origin = ? AND f.destination = ? AND CAST(f.sched_dep AS DATE) = ?
              AND f.sched_dep > ? AND f.status NOT IN ('cancelled', 'departed', 'arrived')
            ORDER BY f.sched_dep, f.flight_id""",
                          [origin.strip().upper(), destination.strip().upper(), date, self.clock])
        return {"flights": [{**{k: (iso(v) if isinstance(v, datetime) else v) for k, v in r.items()},
                             "current_fare": money(r["current_fare"])} for r in rows]}

    def get_distance(self, origin: str, destination: str) -> dict:
        codes = [origin.strip().upper(), destination.strip().upper()]
        found = {r["iata"]: r for r in self._rows(
            "SELECT iata, lat, lon FROM airports WHERE iata IN (?, ?)", codes)}
        missing = [c for c in codes if c not in found]
        if missing:
            return {"error": f"unknown airport code(s): {', '.join(missing)}"}
        a, b = found[codes[0]], found[codes[1]]
        whole = great_circle_km(a["lat"], a["lon"], b["lat"], b["lon"])
        return {"origin": codes[0], "destination": codes[1], "distance_km": whole,
                "method": "great circle (haversine, R = 6371.0 km)"}

    def calculate(self, expression: str) -> dict:
        try:
            value = safe_eval(expression)
        except CalcError as err:
            return {"error": str(err)}
        return {"expression": expression, "result": str(value)}


class CalcError(ValueError):
    pass


_OPS = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
        ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b}


def safe_eval(expression: str) -> Decimal:
    """Numbers, + - * /, parentheses and unary minus, computed in Decimal. Never eval()."""
    if len(expression) > MAX_EXPRESSION:
        raise CalcError(f"expression longer than {MAX_EXPRESSION} characters")
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except SyntaxError:
        raise CalcError("not a valid arithmetic expression") from None

    def ev(node: ast.AST) -> Decimal:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            value = Decimal(repr(node.value))
            if not value.is_finite():
                raise CalcError("number too large")
            return value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            try:
                return _OPS[type(node.op)](ev(node.left), ev(node.right))
            except (DivisionByZero, InvalidOperation, ZeroDivisionError):
                raise CalcError("division by zero") from None
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -ev(node.operand)
        raise CalcError("only numbers, + - * /, parentheses and unary minus are allowed")

    return ev(tree)
