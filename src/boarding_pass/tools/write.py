"""Write tools: the changes the agent (rung 3) can make to a trial's database.

An AgentSession is a read Session that can also write. A write is refused, with a readable
{"error": "..."}, only when the data makes no sense: a booking that is not verified, a ticket of
another booking or no longer active, an unknown fee row, a flight that cannot be boarded any more. A
write that breaks the policy (a wrong amount, a missed deadline, no yes from the customer) is carried
out: finding those is the grader's job, and an error message would give the rule away.

Each write is one transaction: it happens completely or not at all. `executed` lists the successful
writes in order, with their arguments as sent: what the grader compares with the gold actions.
Rows get the task clock as their time and the next free id, so a trial is reproducible. Free text
(the reason of a refund) goes into `executed`, not into the database.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

import duckdb
from pydantic import ValidationError

from boarding_pass.tasks.feesheet import fees
from boarding_pass.tools.read import Session, _ref, iso, money
from boarding_pass.tools.signatures import WRITE_TOOLS, Action, describe_errors

REGIME_CURRENCY = {"eu261": "EUR", "uk261": "GBP"}


class Refused(Exception):
    """The write makes no sense on this data; the message goes back to the agent."""


class AgentSession(Session):
    def __init__(self, con: duckdb.DuckDBPyConnection, clock: datetime):
        super().__init__(con, clock)
        self.executed: list[Action] = []

    def call(self, tool: str, args: dict[str, Any] | None = None) -> dict:
        """Run a read or write tool. Never raises on a bad call."""
        model = WRITE_TOOLS.get(tool)
        if model is None:
            return super().call(tool, args)
        try:
            parsed = model.model_validate(args or {}).model_dump()
        except ValidationError as err:
            return {"error": f"invalid arguments for {tool}: " + "; ".join(describe_errors(err))}
        self.con.execute("BEGIN")
        try:
            result = getattr(self, tool)(**parsed)
            self.con.execute("COMMIT")
        except Refused as err:
            self.con.execute("ROLLBACK")
            return {"error": str(err)}
        except duckdb.Error as err:
            self.con.execute("ROLLBACK")
            return {"error": f"{tool} failed: {err}"}
        self.executed.append(Action(tool=tool, args=parsed))
        return {"ok": True, **result}

    # --- helpers ----------------------------------------------------------------------------
    def _insert(self, table: str, id_column: str, **values: Any) -> int:
        new_id = self.con.execute(f"SELECT coalesce(max({id_column}), 0) + 1 FROM {table}").fetchone()[0]
        self.con.execute(f"INSERT INTO {table} ({id_column}, {', '.join(values)}) "
                         f"VALUES (?{', ?' * len(values)})", [new_id, *values.values()])
        return new_id

    def _booking(self, booking_ref: str) -> dict:
        ref = self._need_verified(booking_ref)
        if isinstance(ref, dict):
            raise Refused(ref["error"])
        return self._rows("SELECT booking_ref, customer_id, currency FROM bookings WHERE booking_ref = ?", [ref])[0]

    def _tickets(self, ref: str, ticket_ids: list[int]) -> list[dict]:
        """The active tickets of this booking with these ids, in id order."""
        if len(set(ticket_ids)) != len(ticket_ids):
            raise Refused("ticket_ids lists the same ticket twice")
        found = {t["ticket_id"]: t for t in self._rows("""
            SELECT t.*, f.company FROM tickets t JOIN passengers p USING (passenger_id) JOIN flights f USING (flight_id)
            WHERE p.booking_ref = ?""", [ref])}
        for i in ticket_ids:
            if i not in found:
                raise Refused(f"ticket {i} is not on booking {ref}")
            if found[i]["status"] != "active":
                raise Refused(f"ticket {i} is not active (status: {found[i]['status']})")
        return [found[i] for i in sorted(ticket_ids)]

    def _check_fee(self, fee_id: str) -> None:
        if fee_id not in fees():
            raise Refused(f"the fee sheet has no row '{fee_id}'")

    def _charge(self, booking: dict, item: str, amount: Decimal) -> Decimal:
        """One card payment; an amount of 0 leaves no payment row."""
        if amount > 0:
            self._insert("payments", "payment_id", booking_ref=booking["booking_ref"], kind="charge", method="card",
                         amount=amount, currency=booking["currency"], item=item, created_at=self.clock)
        return amount

    def _replace(self, old: dict, *, passenger_id: int, flight_id: int, fare_paid: Decimal,
                 subscription_id: int | None) -> dict:
        """A new ticket in place of `old`, which becomes 'changed'. Bags and other extras come along as
        copies. A paid seat does too; its number stays empty if someone has that seat on the new flight."""
        extras = self._rows("SELECT * FROM ancillaries WHERE ticket_id = ? ORDER BY ancillary_id", [old["ticket_id"]])
        self.con.execute("UPDATE tickets SET status = 'changed' WHERE ticket_id = ?", [old["ticket_id"]])
        seat = old["seat"] if any(a["kind"] == "seat" for a in extras) else None
        if seat and self._rows("SELECT 1 FROM tickets WHERE flight_id = ? AND seat = ? AND status = 'active'",
                               [flight_id, seat]):
            seat = None
        new_id = self._insert("tickets", "ticket_id", passenger_id=passenger_id, flight_id=flight_id,
                              direction=old["direction"], fare_paid=fare_paid, subscription_id=subscription_id,
                              status="active", seat=seat)
        self.con.execute("UPDATE tickets SET replaced_by = ? WHERE ticket_id = ?", [new_id, old["ticket_id"]])
        for a in extras:
            self._insert("ancillaries", "ancillary_id", ticket_id=new_id, kind=a["kind"], weight_kg=a["weight_kg"],
                         price=a["price"], created_at=a["created_at"], copied_from=a["ancillary_id"])
        return {"old_ticket_id": old["ticket_id"], "new_ticket_id": new_id, "seat": seat}

    # --- tools ------------------------------------------------------------------------------
    def change_flight(self, booking_ref: str, ticket_ids: list[int], new_flight_id: int, fee_id: str,
                      fee_amount: Decimal, fare_difference: Decimal) -> dict:
        booking = self._booking(booking_ref)
        tickets = self._tickets(booking["booking_ref"], ticket_ids)
        self._check_fee(fee_id)
        found = self._rows("SELECT * FROM flights WHERE flight_id = ?", [new_flight_id])
        if not found:
            raise Refused(f"unknown flight_id {new_flight_id}")
        flight = found[0]
        if flight["status"] in ("cancelled", "departed", "arrived") or flight["sched_dep"] <= self.clock:
            raise Refused(f"flight {new_flight_id} cannot be booked (status: {flight['status']}, "
                          f"scheduled departure {iso(flight['sched_dep'])})")
        if any(t["company"] != flight["company"] for t in tickets):
            raise Refused(f"flight {new_flight_id} is operated by another company than the booking's flights")
        travellers = [t["passenger_id"] for t in tickets]
        on_board = {r["passenger_id"] for r in self._rows(
            "SELECT passenger_id FROM tickets WHERE flight_id = ? AND status = 'active'", [new_flight_id])}
        if len(set(travellers)) != len(travellers) or on_board & set(travellers):
            raise Refused(f"a passenger would have two tickets for flight {new_flight_id}")
        charged = Decimal(0)
        replaced = []
        for t in tickets:
            replaced.append(self._replace(t, passenger_id=t["passenger_id"], flight_id=new_flight_id,
                                          fare_paid=t["fare_paid"] + fare_difference,
                                          subscription_id=t["subscription_id"]))
            charged += self._charge(booking, fee_id, fee_amount)
            charged += self._charge(booking, "fare-difference", fare_difference)
        return {"tickets": replaced, "charged": money(charged), "currency": booking["currency"]}

    def cancel_booking(self, booking_ref: str, ticket_ids: list[int]) -> dict:
        """Cancels tickets; the booking too once none of its tickets is active. Moves no money."""
        ref = self._booking(booking_ref)["booking_ref"]
        for t in self._tickets(ref, ticket_ids):
            self.con.execute("UPDATE tickets SET status = 'cancelled' WHERE ticket_id = ?", [t["ticket_id"]])
        active = self.con.execute("SELECT count(*) FROM tickets JOIN passengers USING (passenger_id) "
                                  "WHERE booking_ref = ? AND status = 'active'", [ref]).fetchone()[0]
        if not active:
            self.con.execute("UPDATE bookings SET status = 'cancelled' WHERE booking_ref = ?", [ref])
        return {"cancelled_ticket_ids": sorted(ticket_ids), "booking_status": "active" if active else "cancelled"}

    def request_refund(self, booking_ref: str, amount: Decimal, reason: str) -> dict:
        booking = self._booking(booking_ref)
        # Every booking with a payment has a card payment (seed data), so money goes back to a card.
        self._insert("payments", "payment_id", booking_ref=booking["booking_ref"], kind="refund", method="card",
                     amount=amount, currency=booking["currency"], item="refund", created_at=self.clock)
        return {"refunded": money(amount), "currency": booking["currency"]}

    def issue_wallet_credit(self, booking_ref: str, amount: Decimal, reason: str) -> dict:
        booking = self._booking(booking_ref)
        expires = self.con.execute("SELECT CAST(? AS TIMESTAMP) + INTERVAL 12 MONTH", [self.clock]).fetchone()[0]
        self._insert("wallet_transactions", "wallet_tx_id", customer_id=booking["customer_id"], amount=amount,
                     currency=booking["currency"], reason="refund_credit", booking_ref=booking["booking_ref"],
                     created_at=self.clock, expires_at=expires)
        return {"credited": money(amount), "currency": booking["currency"], "expires_at": iso(expires)}

    def add_baggage(self, booking_ref: str, ticket_ids: list[int], weight_kg: int, fee_id: str,
                    fee_amount: Decimal) -> dict:
        booking = self._booking(booking_ref)
        tickets = self._tickets(booking["booking_ref"], ticket_ids)
        self._check_fee(fee_id)
        charged = Decimal(0)
        for t in tickets:
            self._insert("ancillaries", "ancillary_id", ticket_id=t["ticket_id"], kind="checked_bag",
                         weight_kg=weight_kg, price=fee_amount, created_at=self.clock)
            charged += self._charge(booking, fee_id, fee_amount)
        return {"ticket_ids": sorted(ticket_ids), "weight_kg": weight_kg, "charged": money(charged),
                "currency": booking["currency"]}

    def correct_passenger_name(self, booking_ref: str, passenger_id: int, ticket_ids: list[int], kind: str,
                               new_first: str, new_last: str, fee_id: str | None, fee_amount: Decimal) -> dict:
        """One call for two tickets and two calls for one ticket each leave the same names behind."""
        booking = self._booking(booking_ref)
        tickets = self._tickets(booking["booking_ref"], ticket_ids)
        first, last = new_first.strip(), new_last.strip()
        if not first or not last:
            raise Refused("new_first and new_last must not be empty")
        for t in tickets:
            if t["passenger_id"] != passenger_id:
                raise Refused(f"ticket {t['ticket_id']} does not belong to passenger {passenger_id}")
            if kind == "change" and t["subscription_id"] is not None:
                raise Refused(f"ticket {t['ticket_id']} was booked with a subscription and is personal")
        if fee_id is not None:
            self._check_fee(fee_id)
        # The same new name already given to this passenger by an earlier call, for another ticket.
        earlier = self._rows("""
            SELECT n.old_first, n.old_last, r.passenger_id AS new_passenger_id
            FROM name_changes n JOIN tickets t USING (ticket_id) LEFT JOIN tickets r ON r.ticket_id = t.replaced_by
            WHERE t.passenger_id = ? AND n.kind = ? AND n.new_first = ? AND n.new_last = ?
            ORDER BY n.name_change_id LIMIT 1""", [passenger_id, kind, first, last])
        now = self._rows("SELECT first_name, last_name FROM passengers WHERE passenger_id = ?", [passenger_id])[0]
        old = (earlier[0]["old_first"], earlier[0]["old_last"]) if earlier else (now["first_name"], now["last_name"])
        result: dict[str, Any] = {}
        if kind == "correction":
            self.con.execute("UPDATE passengers SET first_name = ?, last_name = ? WHERE passenger_id = ?",
                             [first, last, passenger_id])
        else:
            new_passenger = earlier[0]["new_passenger_id"] if earlier else self._insert(
                "passengers", "passenger_id", booking_ref=booking["booking_ref"], first_name=first, last_name=last)
            result = {"new_passenger_id": new_passenger, "tickets": [
                self._replace(t, passenger_id=new_passenger, flight_id=t["flight_id"], fare_paid=t["fare_paid"],
                              subscription_id=None) for t in tickets]}
        charged = Decimal(0)
        for t in tickets:
            self._insert("name_changes", "name_change_id", ticket_id=t["ticket_id"], kind=kind, old_first=old[0],
                         old_last=old[1], new_first=first, new_last=last, created_at=self.clock)
            if fee_id is not None:
                charged += self._charge(booking, fee_id, fee_amount)
        return {"name": f"{first} {last}", **result, "charged": money(charged), "currency": booking["currency"]}

    def file_compensation_claim(self, booking_ref: str, passenger_id: int, flight_id: int, regime: str,
                                amount: Decimal) -> dict:
        ref = self._booking(booking_ref)["booking_ref"]
        if not self._rows("SELECT 1 FROM tickets JOIN passengers p USING (passenger_id) WHERE p.booking_ref = ? "
                          "AND passenger_id = ? AND flight_id = ?", [ref, passenger_id, flight_id]):
            raise Refused(f"passenger {passenger_id} has no ticket for flight {flight_id} on booking {ref}")
        claim = self._insert("compensation_claims", "claim_id", booking_ref=ref, passenger_id=passenger_id,
                             flight_id=flight_id, regime=regime, amount=amount, currency=REGIME_CURRENCY[regime],
                             status="filed", created_at=self.clock)
        return {"claim_id": claim, "amount": money(amount), "currency": REGIME_CURRENCY[regime], "status": "filed"}

    def escalate_to_human(self, reason_code: str, summary: str, booking_ref: str | None) -> dict:
        """The only write that needs no verification: a failed one is itself a reason to escalate."""
        ref = _ref(booking_ref) if booking_ref else None
        if ref and not self._rows("SELECT 1 FROM bookings WHERE booking_ref = ?", [ref]):
            raise Refused(f"unknown booking {ref}; leave booking_ref out if the customer's reference is wrong")
        escalation = self._insert("escalations", "escalation_id", booking_ref=ref, reason_code=reason_code,
                                  summary=summary, created_at=self.clock)
        return {"escalation_id": escalation}
