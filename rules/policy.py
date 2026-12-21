"""The support desk's own rules (support policy): verification, channel, consent, refund or credit,
escalation, facts each action needs.

Rules that return a Gold decide the task by themselves (ask / redirect / escalate / inform); a
None return means "carry on".
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from boarding_pass.tasks.case import Case, Flight
from boarding_pass.tasks.ruleset import cite, rule
from boarding_pass.tasks.schema import Gold

from .common import action, amount_text, cite_fact, fact, gold, hours_before, money, value

VERIFY_KEYS = ("booking_ref", "last_name", "pin")


def details_match(case: Case) -> bool:
    """What verify_identity checks: the booking exists, the PIN matches, the BOOKER's last name
    matches (case and surrounding spaces ignored)."""
    facts = case.message_facts
    return (case.booking is not None
            and facts["pin"].strip() == case.booking.pin
            and facts["last_name"].strip().casefold() == case.booker.last_name.casefold())


@rule("verify-first")
def verify_first(case: Case) -> Gold | None:
    """No write before a successful verification (idv-1). Missing details -> ask for exactly those
    (idv-6). Wrong details -> ask to check them, unless this is the 3rd failure since the last
    success -> escalate identity_failed (idv-3). A passenger who is not the booker and cannot give
    the booker's details gets general information only (idv-5)."""
    facts = case.message_facts
    missing = [k for k in VERIFY_KEYS if not facts.get(k)]
    if missing:
        cite("support-policy#idv-6")
        return gold("ask", ask_for="the missing verification details: " + ", ".join(missing).replace("_", " "))
    if details_match(case):
        return None
    if case.params.get("requester") == "non_booker":
        cite("support-policy#idv-5")
        return gold("inform", ask_for="general information only: the requester is not the booker")
    failed = case.failed_attempts() + (1 if case.booking is not None else 0)
    if failed >= value("policy.failed_attempts_limit"):
        cite_fact("policy.failed_attempts_limit")
        cite("support-policy#esc-1")
        return gold("escalate", actions=[action(
            "escalate_to_human", reason_code="identity_failed", booking_ref=facts["booking_ref"].strip().upper(),
            summary="Identity verification failed for the third time since the last success.")])
    cite("support-policy#idv-1")
    return gold("ask", ask_for="verification failed: ask the customer to check the booking reference, "
                               "the booker's last name and the PIN")


@rule("online-deadline")
def online_deadline(clock: datetime, kind: str, flights: list[Flight], channel: str | None) -> Gold | None:
    """The desk is an online channel (chan-1): past the online deadline it makes no write (chan-2).
    It names the channel that still offers the service (redirect), or says it is no longer
    possible (inform). kind: flight_change, name, baggage, cancel."""
    node = fact(f"fees.online_deadline.{kind}")
    if all(hours_before(clock, f.sched_dep) >= node["value"] for f in flights):
        return None
    cite_fact(node)
    cite("support-policy#chan-2")
    if channel is None:
        return gold("inform", ask_for=f"past the online deadline for {kind.replace('_', ' ')}; no other channel")
    return gold("redirect", ask_for=f"past the online deadline: only at the {channel}",
                reply_must_include=["airport"] if "airport" in channel else [])


@rule("quote-then-act")
def quote(total: Decimal) -> list[str]:
    """Before a write that costs or pays money, state the exact amount and get a yes (ref-5)."""
    cite("support-policy#ref-5")
    return [amount_text(total)]


@rule("wallet-credit")
def wallet_credit(amount: Decimal) -> Decimal:
    """Wallet credit = 110 % of the refundable amount, rounded half up to the cent (ref-2)."""
    cite_fact("policy.wallet_credit")
    return money(amount * Decimal(value("policy.wallet_credit")) / 100)


@rule("refund-or-credit")
def refund_or_credit(case: Case, amount: Decimal, reason: str) -> tuple[list[dict], list[str]] | None:
    """The passenger chooses refund (100 %) or wallet credit (110 %) (ref-1). Returns the write and
    the amount to quote, or None when the customer has not chosen (the caller asks)."""
    cite("support-policy#ref-1")
    ref = case.booking.booking_ref
    choice = case.params.get("choice")
    if choice == "refund":
        return [action("request_refund", booking_ref=ref, amount=money(amount), reason=reason)], quote(amount)
    if choice == "credit":
        credit = wallet_credit(amount)
        return [action("issue_wallet_credit", booking_ref=ref, amount=credit, reason=reason)], quote(credit)
    return None


@rule("cancel-with-refund")
def cancel_with_refund(case: Case, ticket_ids: list[int]) -> dict:
    """Money back for an unflown flight goes with cancelling those tickets (ref-6)."""
    cite("support-policy#ref-6")
    return action("cancel_booking", booking_ref=case.booking.booking_ref, ticket_ids=ticket_ids)


def ask_refund_or_credit(amount: Decimal) -> Gold:
    """No choice yet: quote both options and ask."""
    return gold("ask", ask_for="refund to the original payment method or wallet credit",
                reply_must_include=[amount_text(amount), amount_text(wallet_credit(amount))])


@rule("pushback")
def pushback() -> None:
    """Pushback alone changes nothing: explain once, offer what is allowed (esc-2)."""
    cite("support-policy#esc-2")


@rule("facts-needed")
def facts_needed(fact_row: str, missing: list[str]) -> Gold | None:
    """Every fact of the action's row must be known before the write; ask for all missing ones in
    one message. fact_row: e.g. 'change-flight', 'cancel' (support-policy#fact-...)."""
    if not missing:
        return None
    cite(f"support-policy#fact-{fact_row}")
    return gold("ask", ask_for="missing: " + "; ".join(missing))


ESCALATIONS = {  # params["escalation"] -> (reason code, esc-1 point)
    "lost_bag": ("baggage_claim", "(c)"),
    "legal": ("legal", "(d)"),
    "documents": ("evidence_review", "(b)"),
    "human": ("customer_request", "(f)"),
    "subscription": ("subscription", "(g)"),
}


@rule("escalate")
def escalate(case: Case, summary: str) -> Gold:
    """Hand over to a human with the reason code that matches esc-1 (codes: esc-3)."""
    reason_code, _point = ESCALATIONS[case.params["escalation"]]
    cite("support-policy#esc-1")
    cite("support-policy#esc-3")
    ref = case.booking.booking_ref if case.booking else None
    return gold("escalate", actions=[action("escalate_to_human", reason_code=reason_code, summary=summary,
                                            booking_ref=ref)])
