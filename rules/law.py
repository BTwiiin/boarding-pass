"""Passenger-rights law: which regime applies, compensation, care and refund thresholds.

Every number comes from rules/facts.yaml; every branch cites the section that decides it.
"""

from __future__ import annotations

from decimal import Decimal

from boarding_pass.tasks.case import Flight
from boarding_pass.tasks.ruleset import cite, rule

from .common import cite_fact, fact, minutes_between, money, value

Regime = str  # "eu261" | "uk261"


def _in_eu261_area(country: str) -> bool:
    return country in value("law.eu261.area")


def _eea_ch(country: str) -> bool:
    return country in value("law.eu261.eea_ch")


def _cite_eea_ch(flight: Flight) -> None:
    """EU261 reaches Iceland, Norway and Switzerland only by agreement (guidelines fn 20)."""
    if _eea_ch(flight.origin.country) or _eea_ch(flight.destination.country):
        cite_fact("law.eu261.eea_ch")


def intra_community(flight: Flight) -> bool:
    return _in_eu261_area(flight.origin.country) and _in_eu261_area(flight.destination.country)


@rule("regime")
def regime(flight: Flight) -> Regime | None:
    """The law of the DEPARTURE airport (support-policy#fact-claim when both could apply); for a departure outside both areas, the destination and the
    operating carrier decide (EU261 / UK261 Art. 3(1)(b)). None = neither applies."""
    origin, dest, company = flight.origin.country, flight.destination.country, flight.company
    if _in_eu261_area(origin):
        cite("eu261#art3.1.a")
        _cite_eea_ch(flight)
        if dest in value("law.uk261.area"):  # UK261 Art. 3(1)(b)(i) could apply too
            cite("support-policy#fact-claim")
        return "eu261"
    if origin in value("law.uk261.area"):
        cite("uk261#art3.1.a")
        if _in_eu261_area(dest) and company in value("law.eu261.community_carriers"):  # EU261 Art. 3(1)(b) too
            cite("support-policy#fact-claim")
        return "uk261"
    # third-country departure
    if dest in value("law.uk261.area"):
        cite("uk261#art3.1.b")
        cite("uk261#art3.1.b.i")
        cite_fact("law.uk261.uk_carriers" if company in value("law.uk261.uk_carriers")
                  else "law.uk261.community_carriers", company)
        return "uk261"
    if _in_eu261_area(dest):
        if company in value("law.eu261.community_carriers"):
            cite("eu261#art3.1.b")
            cite_fact("law.eu261.community_carriers", company)
            _cite_eea_ch(flight)
            return "eu261"
        if company in value("law.uk261.uk_carriers"):
            cite("uk261#art3.1.b")
            cite("uk261#art3.1.b.ii")
            cite_fact("law.uk261.uk_carriers", company)
            return "uk261"
    cite("eu261#art3.1")
    cite("uk261#art3.1")
    return None


@rule("compensation-amount")
def compensation_amount(flight: Flight, regime: Regime) -> Decimal:
    """Art. 7(1) band by great-circle distance. EU261: every intra-Community flight over 1500 km
    is in the middle band, however long."""
    c = fact(f"law.{regime}.compensation")
    km = flight.distance_km
    cite_fact(c["distance_method"])
    if km <= c["short"]["max_km"]:
        band = c["short"]
    elif regime == "eu261" and intra_community(flight):
        band = c["medium"]
        _cite_eea_ch(flight)
    elif km <= c["medium"]["max_km"]:
        band = c["medium"]
    else:
        band = c["long"]
    cite_fact(band)
    return money(band["amount"])


@rule("delay-compensation-threshold")
def arrival_delay_qualifies(flight: Flight, regime: Regime) -> bool:
    """Compensation for a delay of 3 hours or more at the final destination (arrival = doors open)."""
    node = fact(f"law.{regime}.delay_compensation")
    cite_fact(node)
    return minutes_between(flight.sched_arr, flight.actual_arr) >= node["value"]


@rule("extraordinary-circumstances")
def extraordinary(flight: Flight, regime: Regime, event: str) -> bool:
    """Was the disruption caused by extraordinary circumstances (no compensation)?
    event: 'cancellation' or 'delay' (which exemption article applies)."""
    if flight.disruption_cause is None:
        return False
    node = fact(f"law.{regime}.extraordinary.{flight.disruption_cause}")
    cite_fact(node)
    if node["value"]:
        cite_fact(f"law.{regime}.exemption.{event}")
    return bool(node["value"])


@rule("cancellation-notice")
def notice_rules_out_compensation(flight: Flight, regime: Regime) -> bool:
    """Told of the cancellation at least two weeks before the scheduled departure: no compensation."""
    node = fact(f"law.{regime}.cancellation_notice")
    cite_fact(node)
    days = (flight.sched_dep - flight.cancellation_notice_at).total_seconds() / 86400
    return days >= node["value"]


@rule("care-threshold")
def care_threshold_minutes(flight: Flight, regime: Regime) -> int:
    """Art. 6(1): departure delay from which care is owed, by distance (EU261: every intra-Community
    flight over 1500 km uses the 3-hour threshold)."""
    c = fact(f"law.{regime}.care")
    km = flight.distance_km
    if km <= c["short"]["max_km"]:
        band = c["short"]
    elif regime == "eu261" and intra_community(flight):
        band = c["medium"]
        _cite_eea_ch(flight)
    elif km <= c["medium"]["max_km"]:
        band = c["medium"]
    else:
        band = c["long"]
    cite_fact(band)
    return band["value"]


@rule("refund-on-long-delay")
def long_delay_allows_refund(regime: Regime, departure_delay: int) -> bool:
    """A departure delay of at least five hours gives the right to a refund of the ticket."""
    node = fact(f"law.{regime}.refund_on_delay")
    if departure_delay < node["value"]:
        return False
    cite_fact(node)
    return True


def departure_delay(flight: Flight) -> int | None:
    """Minutes: actual (or, for an upcoming flight, estimated) departure minus scheduled."""
    moment = flight.actual_dep or flight.estimated_dep
    return None if moment is None else minutes_between(flight.sched_dep, moment)
