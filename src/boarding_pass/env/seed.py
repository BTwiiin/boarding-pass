"""Seed-data generator: writes the base world (one CSV per table) to data/seed/.

Everything is derived from one random.Random(SEED) plus Faker instances with fixed seeds, so the same
code and the same locked dependencies give byte-identical CSVs. Nothing reads the clock. IDs are
sequential integers per table, starting at 1. All people, bookings and money are invented; company
names and flight-number prefixes are placeholders that are filled in at run time.

Run it with `boarding-pass env seed`. See docs/environment.md for what each table is for.
"""

from __future__ import annotations

import csv
import math
import random
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from faker import Faker

from boarding_pass.env.law_areas import area

SEED = 20260601
WORLD_DATE = datetime(2026, 6, 1, 0, 0)  # reference "now" of the base world (UTC)
FIRST_FLIGHT_DAY = date(2026, 4, 15)
LAST_FLIGHT_DAY = date(2026, 8, 15)

REPO_ROOT = Path(__file__).resolve().parents[3]
SEED_DIR = REPO_ROOT / "data" / "seed"
FEES_PATH = REPO_ROOT / "data" / "public" / "synthetic" / "fees.md"

# Column order of every table = the DDL order in schema.sql (COPY loads by position).
TABLES: dict[str, list[str]] = {
    "companies": ["company", "name", "currency", "gcc_doc_id"],
    "airports": ["iata", "city", "country", "lat", "lon"],
    "flights": [
        "flight_id", "flight_number", "company", "origin", "destination", "sched_dep", "sched_arr",
        "status", "actual_dep", "actual_arr", "estimated_dep", "estimated_arr", "cancellation_notice_at",
        "disruption_cause", "current_fare",
    ],
    "customers": ["customer_id", "first_name", "last_name", "email"],
    "subscriptions": [
        "subscription_id", "customer_id", "plan_country", "plan_type", "start_date", "end_date",
        "first_month_fee", "monthly_fee", "currency", "status", "auto_renew",
    ],
    "bookings": ["booking_ref", "customer_id", "pin", "currency", "status", "created_at"],
    "passengers": ["passenger_id", "booking_ref", "customer_id", "first_name", "last_name"],
    "tickets": [
        "ticket_id", "passenger_id", "flight_id", "direction", "fare_paid", "subscription_id", "status",
        "replaced_by", "seat", "checked_in_at",
    ],
    "ancillaries": ["ancillary_id", "ticket_id", "kind", "weight_kg", "price", "created_at", "copied_from"],
    "payments": ["payment_id", "booking_ref", "kind", "method", "amount", "currency", "item", "created_at"],
    "wallet_transactions": [
        "wallet_tx_id", "customer_id", "amount", "currency", "reason", "booking_ref", "created_at", "expires_at",
    ],
    "name_changes": [
        "name_change_id", "ticket_id", "kind", "old_first", "old_last", "new_first", "new_last", "created_at",
    ],
    "compensation_claims": [
        "claim_id", "booking_ref", "passenger_id", "flight_id", "regime", "amount", "currency", "status",
        "created_at",
    ],
    "escalations": ["escalation_id", "booking_ref", "reason_code", "summary", "created_at"],
    "verification_attempts": ["attempt_id", "booking_ref", "success", "attempted_at"],
}

# ---------------------------------------------------------------------------------------------------
# Static reference data
# ---------------------------------------------------------------------------------------------------

COMPANIES = [
    {"company": "hu", "name": "{COMPANY_HU}", "currency": "EUR", "gcc_doc_id": "gcc-hu"},
    {"company": "uk", "name": "{COMPANY_UK}", "currency": "GBP", "gcc_doc_id": "gcc-uk"},
    {"company": "mt", "name": "{COMPANY_MT}", "currency": "EUR", "gcc_doc_id": "gcc-mt"},
]
CURRENCY = {c["company"]: c["currency"] for c in COMPANIES}
CARRIER = {"hu": "{CARRIER_HU}", "uk": "{CARRIER_UK}", "mt": "{CARRIER_MT}"}
FLIGHT_NUMBER_BASE = {"hu": 2000, "uk": 5000, "mt": 4000}

# Real IATA codes and cities; coordinates in decimal degrees (airport reference points, rounded).
# Which law applies is not stored: law_areas.area(country) gives it on the test side only.
AIRPORTS = [
    ("ATH", "Athens", "GR", 37.9364, 23.9445),
    ("BCN", "Barcelona", "ES", 41.2971, 2.0785),
    ("BGY", "Bergamo", "IT", 45.6739, 9.7042),
    ("BHX", "Birmingham", "GB", 52.4539, -1.7480),
    ("BRS", "Bristol", "GB", 51.3827, -2.7191),
    ("BUD", "Budapest", "HU", 47.4369, 19.2556),
    ("CLJ", "Cluj-Napoca", "RO", 46.7852, 23.6862),
    ("DEB", "Debrecen", "HU", 47.4889, 21.6153),
    ("DXB", "Dubai", "AE", 25.2532, 55.3657),
    ("EDI", "Edinburgh", "GB", 55.9500, -3.3725),
    ("EIN", "Eindhoven", "NL", 51.4501, 5.3745),
    ("FCO", "Rome", "IT", 41.8003, 12.2389),
    ("GVA", "Geneva", "CH", 46.2381, 6.1090),
    ("HRG", "Hurghada", "EG", 27.1783, 33.7994),
    ("KEF", "Reykjavik", "IS", 63.9850, -22.6056),
    ("KRK", "Krakow", "PL", 50.0777, 19.7848),
    ("KTW", "Katowice", "PL", 50.4743, 19.0800),
    ("LCA", "Larnaca", "CY", 34.8751, 33.6249),
    ("LGW", "London", "GB", 51.1481, -0.1903),
    ("LIS", "Lisbon", "PT", 38.7813, -9.1359),
    ("LPA", "Las Palmas de Gran Canaria", "ES", 27.9319, -15.3866),
    ("LPL", "Liverpool", "GB", 53.3336, -2.8497),
    ("LTN", "London", "GB", 51.8747, -0.3683),
    ("MAD", "Madrid", "ES", 40.4719, -3.5626),
    ("MLA", "Malta", "MT", 35.8575, 14.4775),
    ("OTP", "Bucharest", "RO", 44.5711, 26.0850),
    ("RAK", "Marrakesh", "MA", 31.6069, -8.0363),
    ("SKP", "Skopje", "MK", 41.9616, 21.6214),
    ("SOF", "Sofia", "BG", 42.6967, 23.4114),
    ("TFS", "Tenerife", "ES", 28.0445, -16.5725),
    ("TIA", "Tirana", "AL", 41.4147, 19.7206),
    ("TLV", "Tel Aviv", "IL", 32.0114, 34.8867),
    ("TRF", "Sandefjord", "NO", 59.1867, 10.2586),
    ("VIE", "Vienna", "AT", 48.1103, 16.5697),
    ("WAW", "Warsaw", "PL", 52.1657, 20.9671),
]
AIRPORT = {a[0]: a for a in AIRPORTS}

# Route pairs (company, a, b, flights per direction). Each pair is flown both ways (a->b and b->a),
# so return trips are possible. The list is chosen so that every company has each plausible route
# type at least 3 times per direction and every EU261 distance band is present.
ROUTES = [
    # hu: eu<->eu
    ("hu", "BUD", "FCO", 3), ("hu", "BUD", "BCN", 2), ("hu", "WAW", "TFS", 2), ("hu", "OTP", "MAD", 2),
    ("hu", "KTW", "EIN", 2), ("hu", "BUD", "KEF", 1), ("hu", "BUD", "LCA", 2), ("hu", "SOF", "LIS", 2),
    ("hu", "DEB", "BGY", 2),
    # hu: eu<->uk
    ("hu", "BUD", "LTN", 3), ("hu", "KTW", "LTN", 2), ("hu", "OTP", "LGW", 2), ("hu", "CLJ", "LTN", 2),
    # hu: eu<->other
    ("hu", "BUD", "DXB", 2), ("hu", "KTW", "TLV", 2), ("hu", "BUD", "TIA", 2), ("hu", "WAW", "HRG", 1),
    ("hu", "BUD", "SKP", 2),
    # hu: uk<->other
    ("hu", "LTN", "TLV", 2), ("hu", "LGW", "HRG", 1), ("hu", "LTN", "SKP", 1),
    # mt: eu<->eu
    ("mt", "MLA", "FCO", 3), ("mt", "VIE", "BCN", 2), ("mt", "LCA", "ATH", 2), ("mt", "VIE", "LPA", 1),
    ("mt", "BGY", "ATH", 1), ("mt", "MLA", "TRF", 1), ("mt", "VIE", "KEF", 1),
    # mt: eu<->uk
    ("mt", "VIE", "LTN", 2), ("mt", "FCO", "LGW", 2), ("mt", "MLA", "BRS", 1),
    # mt: eu<->other
    ("mt", "VIE", "TLV", 2), ("mt", "FCO", "RAK", 1), ("mt", "VIE", "DXB", 1), ("mt", "LCA", "DXB", 1),
    # mt: uk<->other
    ("mt", "LGW", "RAK", 2), ("mt", "LGW", "TLV", 1),
    # uk: uk<->eu (every uk flight touches a UK airport)
    ("uk", "LTN", "BUD", 2), ("uk", "LGW", "ATH", 2), ("uk", "BHX", "KRK", 1), ("uk", "EDI", "WAW", 1),
    ("uk", "LPL", "OTP", 1), ("uk", "LTN", "OTP", 1), ("uk", "BRS", "KRK", 1), ("uk", "LTN", "SOF", 1),
    ("uk", "LGW", "LCA", 1),
    # uk: uk<->other
    ("uk", "BHX", "RAK", 2), ("uk", "LTN", "TIA", 1), ("uk", "EDI", "HRG", 1), ("uk", "LTN", "DXB", 1),
]

# Arrival delays of past flights (minutes, cause): includes the edge cases 2:59 and 3:00.
PAST_DELAYS = [
    (45, "atc_restriction"), (95, "technical"), (119, "crew_shortage"), (150, "weather"),
    (179, "technical"), (179, "crew_shortage"), (180, "technical"), (180, "weather"),
    (200, "crew_shortage"), (235, "technical"),
    (275, "bird_strike"), (310, "technical"), (420, "airport_strike"),
]
# Cancellations: (notice before scheduled departure, cause). Includes exactly 14 and exactly 7 days.
PAST_CANCELLATIONS = [
    (timedelta(days=14), "technical"), (timedelta(days=21, hours=6), "political_unrest"),
    (timedelta(days=7), "crew_shortage"), (timedelta(days=10, hours=3), "airport_strike"),
    (timedelta(hours=5), "technical"), (timedelta(days=2, hours=8), "weather"),
]
FUTURE_CANCELLATIONS = [
    (timedelta(days=14), "crew_shortage"), (timedelta(days=30), "technical"),
    (timedelta(days=45, hours=2), "political_unrest"), (timedelta(days=60), "crew_shortage"),
    (timedelta(days=7), "technical"), (timedelta(days=9, hours=4), "airport_strike"),
    (timedelta(days=12, hours=7), "crew_shortage"), (timedelta(days=6, hours=20), "technical"),
    (timedelta(days=3), "weather"), (timedelta(days=1, hours=2), "security"),
]
# Upcoming delayed flights (not yet departed at the world date): expected departure delay in minutes
# per care band of EU261 Art. 6(1):
#   (a) 2 h or more: flights of 1,500 km or less                          -> "short"
#   (b) 3 h or more: all intra-Community flights of more than 1,500 km     -> "medium", "long_eu"
#                    and all other flights between 1,500 and 3,500 km
#   (c) 4 h or more: all other flights (over 3,500 km, not intra-Community) -> "long_other"
# Intra-Community = both airports in an EU261 country (law_areas). Each band has a delay just below and one exactly at
# its threshold (x:55 / x:00); "long_other" also has 3:20, where (b) and (c) give different answers,
# on a route with an EU airport ("long_other_eu", so that EU261 can apply to it); two flights are
# delayed 5 h or more (the refund option, Art. 6(1)(iii)).
# Order matters: "long_other_eu" flights are also "long_other", so they are picked first.
DISTANCE_BANDS = ("short", "medium", "long_eu", "long_other_eu", "long_other")
UPCOMING_DELAYS = [
    ("short", 45, "atc_restriction"), ("short", 115, "technical"), ("short", 120, "weather"),
    ("short", 300, "crew_shortage"),
    ("medium", 150, "security"), ("medium", 175, "crew_shortage"), ("medium", 180, "technical"),
    ("medium", 330, "technical"),
    ("long_eu", 175, "weather"), ("long_eu", 180, "technical"),
    ("long_other_eu", 200, "crew_shortage"), ("long_other", 235, "technical"),
    ("long_other", 240, "atc_restriction"),
]
UPCOMING_WINDOW = timedelta(hours=40)  # delays are known shortly before departure
SPARE_NEAR_TERM = 3  # extra soon-departing flights per band, left for short-notice cancellations

LOCALES = ["pl_PL", "hu_HU", "ro_RO", "en_GB"]
# Booker locale mix per operating company.
LOCALE_WEIGHTS = {
    "hu": [30, 40, 25, 5],
    "mt": [25, 20, 25, 30],
    "uk": [20, 10, 15, 55],
}
LOCALE_COUNTRY = {"pl_PL": "PL", "hu_HU": "HU", "ro_RO": "RO", "en_GB": "GB"}
EMAIL_DOMAINS = ["example.com", "example.org", "example.net"]
REF_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0, O, 1, I

# Invented subscription fees: (first month, monthly) per plan type and currency.
SUBSCRIPTION_FEES = {
    ("one_way", "EUR"): ("59.99", "34.99"),
    ("return", "EUR"): ("89.99", "54.99"),
    ("one_way", "GBP"): ("49.99", "29.99"),
    ("return", "GBP"): ("79.99", "47.99"),
}
# Token flights are kept to dates that fall in no subscription blackout period (terms 6.1) for the
# plan countries used here.
TOKEN_DAYS = [(date(2026, 5, 4), date(2026, 5, 22)), (date(2026, 6, 2), date(2026, 7, 17))]

N_BOOKINGS = 250  # regular (non-token) bookings
N_NEW_CUSTOMERS = 200
SEAT_LETTERS = "ABCDEF"
LEGROOM_ROWS = (1, 2, 12, 13)
SEAT_ROWS = range(1, 31)

# ---------------------------------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------------------------------

CENT = Decimal("0.01")


def money(x: float | str | Decimal) -> Decimal:
    return Decimal(str(x)).quantize(CENT, rounding=ROUND_HALF_UP)


def distance_km(a: str, b: str) -> float:
    """Great-circle distance between two airports (haversine, R = 6371 km)."""
    _, _, _, lat1, lon1 = AIRPORT[a]
    _, _, _, lat2, lon2 = AIRPORT[b]
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def airport_area(iata: str) -> str:
    """'eu', 'uk' or 'other' for an airport, from its country (test-side, see law_areas)."""
    return area(AIRPORT[iata][2])


def distance_band(a: str, b: str) -> str:
    """Care band of EU261 Art. 6(1) (see UPCOMING_DELAYS)."""
    km = distance_km(a, b)
    if km <= 1500:
        return "short"
    if km <= 3500:
        return "medium"
    return "long_eu" if airport_area(a) == airport_area(b) == "eu" else "long_other"


def in_band(f: dict, band: str) -> bool:
    """Whether a flight belongs to a band of DISTANCE_BANDS ("long_other_eu" is a subset of
    "long_other": not intra-Community, over 3,500 km, one airport in an EU261 country)."""
    if band == "long_other_eu":
        return (distance_band(f["origin"], f["destination"]) == "long_other"
                and "eu" in (airport_area(f["origin"]), airport_area(f["destination"])))
    return distance_band(f["origin"], f["destination"]) == band


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    for day in (d.day, 30, 29, 28):
        try:
            return date(year, month, day)
        except ValueError:
            continue
    raise ValueError(d)


def minute(dt: datetime) -> datetime:
    return dt.replace(second=0, microsecond=0)


def ascii_slug(text: str) -> str:
    text = text.replace("ł", "l").replace("Ł", "L")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]", "", text.lower())


def other_gender_surname(last: str, to_female: bool) -> str:
    """Polish surnames agree with gender (Kowalski / Kowalska); others are left unchanged."""
    pairs = [("ski", "ska"), ("cki", "cka"), ("dzki", "dzka"), ("ny", "na")]
    for male, female in pairs:
        if to_female and last.endswith(male):
            return last[: -len(male)] + female
        if not to_female and last.endswith(female):
            return last[: -len(female)] + male
    return last


def load_fees(path: Path = FEES_PATH) -> dict[str, dict[str, Decimal]]:
    """Fee-sheet rows with amounts: {row id: {'EUR': amount, 'GBP': amount}}."""
    fees: dict[str, dict[str, Decimal]] = {}
    header: list[str] | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("|"):
            header = None
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if header is None:
            header = cells
            continue
        if set("".join(cells)) <= set("-: "):
            continue
        row = dict(zip(header, cells))
        eur, gbp = row.get("EUR (Hungary, Malta)"), row.get("GBP (UK)")
        if eur and gbp and eur != "–" and gbp != "–":
            fees[row["id"]] = {"EUR": Decimal(eur), "GBP": Decimal(gbp)}
    return fees


# ---------------------------------------------------------------------------------------------------
# The generator
# ---------------------------------------------------------------------------------------------------


@dataclass
class Person:
    first: str
    last: str
    locale: str
    female: bool


@dataclass
class World:
    rng: random.Random
    fakers: dict[str, Faker]
    fees: dict[str, dict[str, Decimal]]
    rows: dict[str, list[dict]] = field(default_factory=lambda: {t: [] for t in TABLES})
    # bookkeeping that is not written to CSV
    customer_person: dict[int, Person] = field(default_factory=dict)
    emails: set[str] = field(default_factory=set)
    refs: set[str] = field(default_factory=set)
    flight: dict[int, dict] = field(default_factory=dict)
    fares_on_flight: dict[int, set[Decimal]] = field(default_factory=dict)
    seats_on_flight: dict[int, set[str]] = field(default_factory=dict)
    booking_legs: dict[str, list[int]] = field(default_factory=dict)
    booking_company: dict[str, str] = field(default_factory=dict)

    # --- people -------------------------------------------------------------------------------
    def person(self, locale: str, female: bool | None = None) -> Person:
        fk = self.fakers[locale]
        if female is None:
            female = self.rng.random() < 0.5
        if female:
            return Person(fk.first_name_female(), fk.last_name_female(), locale, True)
        return Person(fk.first_name_male(), fk.last_name_male(), locale, False)

    def relative(self, of: Person) -> Person:
        """Someone sharing the person's surname (gender-adjusted for Polish surnames)."""
        p = self.person(of.locale)
        last = of.last if p.female == of.female else other_gender_surname(of.last, p.female)
        return Person(p.first, last, of.locale, p.female)

    def new_customer(self, locale: str) -> int:
        p = self.person(locale)
        existing = [c for c in self.customer_person.values() if c.locale == locale]
        if existing and self.rng.random() < 0.08:  # unrelated customers who share a surname
            other = self.rng.choice(existing)
            p.last = other.last if other.female == p.female else other_gender_surname(other.last, p.female)
        base = f"{ascii_slug(p.first)}.{ascii_slug(p.last)}"
        email = f"{base}@{self.rng.choice(EMAIL_DOMAINS)}"
        while email in self.emails:
            email = f"{base}{self.rng.randint(2, 99)}@{self.rng.choice(EMAIL_DOMAINS)}"
        self.emails.add(email)
        cid = len(self.rows["customers"]) + 1
        self.rows["customers"].append(
            {"customer_id": cid, "first_name": p.first, "last_name": p.last, "email": email}
        )
        self.customer_person[cid] = p
        return cid

    # --- flights ------------------------------------------------------------------------------
    def make_flights(self) -> None:
        rng = self.rng
        drafts = []
        taken: set[tuple[str, date]] = set()
        window_days = (LAST_FLIGHT_DAY - FIRST_FLIGHT_DAY).days
        counter = {c: 0 for c in CARRIER}
        for company, a, b, n in ROUTES:
            num = FLIGHT_NUMBER_BASE[company] + 2 * counter[company]
            counter[company] += 1
            km = distance_km(a, b)
            block = timedelta(minutes=5 * math.ceil((30 + km / 780 * 60) / 5))
            base_fare = 12 + 0.05 * km
            for origin, dest, number in ((a, b, num), (b, a, num + 1)):
                flight_number = f"{CARRIER[company]}{number}"
                dep_minutes = 5 * rng.randrange(48, 241)  # 04:00 to 20:00 UTC
                for _ in range(n):
                    while True:
                        if rng.random() < 0.15:  # extra flights around the world date
                            day = date(2026, 5, 30) + timedelta(days=rng.randrange(5))
                        else:
                            day = FIRST_FLIGHT_DAY + timedelta(days=rng.randrange(window_days + 1))
                        dep = datetime.combine(day, datetime.min.time()) + timedelta(minutes=dep_minutes)
                        # no past flight may still be in the air (or late) at the world date
                        while dep < WORLD_DATE < dep + block + timedelta(hours=1):
                            dep -= timedelta(days=1)
                        if (flight_number, dep.date()) not in taken:
                            break
                    taken.add((flight_number, dep.date()))
                    fare = money(base_fare * rng.uniform(0.6, 1.9))
                    fare = Decimal(int(fare)) + Decimal("0.99")
                    if CURRENCY[company] == "GBP":
                        fare = Decimal(int(fare * Decimal("0.85"))) + Decimal("0.99")
                    drafts.append({
                        "flight_number": flight_number, "company": company, "origin": origin,
                        "destination": dest, "sched_dep": dep, "sched_arr": dep + block,
                        "status": None, "actual_dep": None, "actual_arr": None,
                        "estimated_dep": None, "estimated_arr": None, "cancellation_notice_at": None, "disruption_cause": None, "current_fare": fare,
                    })
        self._ensure_near_term_flights(drafts, taken)
        drafts.sort(key=lambda f: (f["sched_dep"], f["flight_number"]))
        for i, f in enumerate(drafts, start=1):
            f["flight_id"] = i
            self.flight[i] = f
        self.rows["flights"] = drafts
        self._assign_flight_states()

    def _ensure_near_term_flights(self, drafts: list[dict], taken: set[tuple[str, date]]) -> None:
        """Move a few later flights of each distance band to just after the world date, so every
        band has enough upcoming flights for the delay cases in UPCOMING_DELAYS."""
        rng = self.rng

        def near(f: dict) -> bool:
            return WORLD_DATE + timedelta(hours=1) <= f["sched_dep"] < WORLD_DATE + UPCOMING_WINDOW

        for band in DISTANCE_BANDS:
            need = sum(1 for b, _, _ in UPCOMING_DELAYS if b == band) + SPARE_NEAR_TERM
            band_flights = [f for f in drafts if in_band(f, band)]
            have = sum(1 for f in band_flights if near(f))
            movable = [f for f in band_flights if f["sched_dep"] >= WORLD_DATE + timedelta(days=7)]
            rng.shuffle(movable)
            for f in movable:
                if have >= need:
                    break
                for day in (WORLD_DATE.date(), WORLD_DATE.date() + timedelta(days=1)):
                    dep = datetime.combine(day, f["sched_dep"].time())
                    if (f["flight_number"], day) in taken or not near({"sched_dep": dep}):
                        continue
                    taken.discard((f["flight_number"], f["sched_dep"].date()))
                    taken.add((f["flight_number"], day))
                    block = f["sched_arr"] - f["sched_dep"]
                    f["sched_dep"], f["sched_arr"] = dep, dep + block
                    have += 1
                    break

    def _assign_flight_states(self) -> None:
        rng = self.rng
        flights = self.rows["flights"]
        past = [f for f in flights if f["sched_dep"] < WORLD_DATE]
        future = [f for f in flights if f["sched_dep"] >= WORLD_DATE]
        pool = past[:]
        rng.shuffle(pool)
        for minutes, cause in PAST_DELAYS:
            f = next(f for f in pool if f["status"] is None
                     and f["sched_arr"] + timedelta(minutes=minutes + 15) < WORLD_DATE)
            dep_delay = max(0, minutes + rng.randint(-10, 10))
            f.update(status="arrived", disruption_cause=cause,
                     actual_dep=f["sched_dep"] + timedelta(minutes=dep_delay),
                     actual_arr=f["sched_arr"] + timedelta(minutes=minutes))
        for notice, cause in PAST_CANCELLATIONS:
            f = next(f for f in pool if f["status"] is None)
            f.update(status="cancelled", disruption_cause=cause, cancellation_notice_at=f["sched_dep"] - notice)
        for f in past:
            if f["status"] is None:
                dep_delay = rng.randint(-5, 20)
                arr_delay = min(14, max(-15, dep_delay + rng.randint(-15, 5)))
                f.update(status="arrived",
                         actual_dep=f["sched_dep"] + timedelta(minutes=dep_delay),
                         actual_arr=f["sched_arr"] + timedelta(minutes=arr_delay))
        # future: soon-departing flights already known to be delayed, with estimated times
        soon = [f for f in future if f["sched_dep"] < WORLD_DATE + UPCOMING_WINDOW]
        rng.shuffle(soon)
        for band, minutes, cause in UPCOMING_DELAYS:
            f = next(f for f in soon if f["status"] is None and in_band(f, band))
            delay = timedelta(minutes=minutes)
            f.update(status="delayed", disruption_cause=cause,
                     estimated_dep=f["sched_dep"] + delay, estimated_arr=f["sched_arr"] + delay)
        pool = future[:]
        rng.shuffle(pool)
        for notice, cause in FUTURE_CANCELLATIONS:
            # passengers have already been told, so the notice lies before the world date
            f = next(f for f in pool if f["status"] is None
                     and f["sched_dep"] - notice < WORLD_DATE - timedelta(hours=1))
            f.update(status="cancelled", disruption_cause=cause, cancellation_notice_at=f["sched_dep"] - notice)
        for f in future:
            if f["status"] is None:
                f["status"] = "scheduled"

    # --- bookings -----------------------------------------------------------------------------
    def new_ref(self) -> str:
        while True:
            ref = "".join(self.rng.choice(REF_ALPHABET) for _ in range(6))
            if ref not in self.refs:
                self.refs.add(ref)
                return ref

    def itinerary(self, anchor: dict, want_return: bool) -> list[dict]:
        if not want_return:
            return [anchor]
        reverse = [f for f in self.rows["flights"]
                   if f["company"] == anchor["company"] and f["origin"] == anchor["destination"]
                   and f["destination"] == anchor["origin"]]
        options = []
        for g in reverse:
            if anchor["sched_arr"] + timedelta(hours=12) <= g["sched_dep"] <= anchor["sched_dep"] + timedelta(days=45):
                options.append([anchor, g])
            if g["sched_arr"] + timedelta(hours=12) <= anchor["sched_dep"] <= g["sched_dep"] + timedelta(days=45):
                options.append([g, anchor])
        return self.rng.choice(options) if options else [anchor]

    def created_at(self, legs: list[dict], lead: timedelta) -> datetime:
        latest = legs[0]["sched_dep"] - timedelta(hours=2)
        for f in legs:  # nobody books a flight after its cancellation was announced
            if f["cancellation_notice_at"] is not None:
                latest = min(latest, f["cancellation_notice_at"] - timedelta(hours=1))
        latest = min(latest, WORLD_DATE - timedelta(minutes=1))
        created = min(legs[0]["sched_dep"] - lead, latest)
        if created == WORLD_DATE - timedelta(minutes=1):
            created -= timedelta(minutes=self.rng.randrange(60, 72 * 60))
        return minute(created)

    def fare_for(self, flight: dict) -> Decimal:
        used = self.fares_on_flight.setdefault(flight["flight_id"], set())
        while True:
            fare = flight["current_fare"] * Decimal(str(round(self.rng.uniform(0.45, 1.5), 3)))
            fare = max(Decimal("9.99"), Decimal(int(fare)) + Decimal("0.99"))
            if fare != flight["current_fare"] and fare not in used:
                used.add(fare)
                return fare

    def add_booking(self, booker: int, legs: list[dict], created: datetime,
                    travellers: list[tuple[Person, int | None]], token_sub: int | None = None) -> str:
        """travellers: (person, customer_id or None). With token_sub, the traveller whose
        customer_id is set travels on subscription tokens."""
        ref = self.new_ref()
        company = legs[0]["company"]
        self.rows["bookings"].append({
            "booking_ref": ref, "customer_id": booker, "pin": f"{self.rng.randrange(10000):04d}",
            "currency": CURRENCY[company], "status": "active", "created_at": created,
        })
        self.booking_legs[ref] = [f["flight_id"] for f in legs]
        self.booking_company[ref] = company
        for person, cid in travellers:
            pid = len(self.rows["passengers"]) + 1
            self.rows["passengers"].append({
                "passenger_id": pid, "booking_ref": ref, "customer_id": cid,
                "first_name": person.first, "last_name": person.last,
            })
            for f, direction in zip(legs, ("outbound", "return")):
                token = token_sub is not None and cid is not None
                tid = len(self.rows["tickets"]) + 1
                ticket = {
                    "ticket_id": tid, "passenger_id": pid, "flight_id": f["flight_id"], "direction": direction,
                    "fare_paid": Decimal("0.00") if token else self.fare_for(f),
                    "subscription_id": token_sub if token else None, "status": "active",
                    "replaced_by": None, "seat": None, "checked_in_at": None,
                }
                self.rows["tickets"].append(ticket)
                self._ancillaries_and_check_in(ticket, f, created)
        return ref

    def _free_seat(self, flight_id: int, legroom: bool) -> str:
        used = self.seats_on_flight.setdefault(flight_id, set())
        rows = [r for r in SEAT_ROWS if (r in LEGROOM_ROWS) == legroom]
        while True:
            seat = f"{self.rng.choice(rows)}{self.rng.choice(SEAT_LETTERS)}"
            if seat not in used:
                used.add(seat)
                return seat

    def _ancillaries_and_check_in(self, ticket: dict, f: dict, booked: datetime) -> None:
        rng = self.rng
        currency = CURRENCY[f["company"]]
        latest_purchase = min(f["sched_dep"] - timedelta(hours=3), WORLD_DATE - timedelta(minutes=1))
        if f["cancellation_notice_at"] is not None:
            latest_purchase = min(latest_purchase, f["cancellation_notice_at"] - timedelta(minutes=1))

        def when() -> tuple[datetime, str]:
            if rng.random() < 0.7 or latest_purchase - booked < timedelta(hours=2):
                return booked, "booking"
            span = int((latest_purchase - booked).total_seconds() // 60)
            return minute(booked + timedelta(minutes=rng.randrange(60, span))), "later"

        def add(kind: str, weight: int | None, item: str, at: datetime) -> None:
            self.rows["ancillaries"].append({
                "ancillary_id": len(self.rows["ancillaries"]) + 1, "ticket_id": ticket["ticket_id"],
                "kind": kind, "weight_kg": weight, "price": self.fees[item][currency], "created_at": at,
                "copied_from": None, "_item": item,
            })

        if rng.random() < 0.25:
            weight = rng.choices([10, 20, 32], weights=[3, 5, 2])[0]
            at, timing = when()
            add("checked_bag", weight, f"checked-bag-{weight}kg-{timing}", at)
        if rng.random() < 0.15:
            at, timing = when()
            add("extra_onboard_bag", None, f"extra-onboard-bag-{timing}", at)
        if rng.random() < 0.20:
            legroom = rng.random() < 0.25
            at, _ = when()
            add("seat", None, "seat-extra-legroom" if legroom else "seat-standard", at)
            ticket["seat"] = self._free_seat(f["flight_id"], legroom)

        # check-in: only for flights departing within 48 h of the world date (or earlier)
        dep = f["sched_dep"]
        if f["status"] == "cancelled" or dep > WORLD_DATE + timedelta(hours=48):
            return
        lo = max(dep - timedelta(hours=48), booked + timedelta(minutes=5))
        hi = min(dep - timedelta(hours=2), WORLD_DATE - timedelta(minutes=1))
        chance = 0.92 if dep < WORLD_DATE else 0.5
        if hi <= lo or rng.random() >= chance:
            return
        span = int((hi - lo).total_seconds() // 60)
        ticket["checked_in_at"] = minute(lo + timedelta(minutes=rng.randrange(max(1, span))))
        if ticket["seat"] is None:
            ticket["seat"] = self._free_seat(f["flight_id"], legroom=False)

    def make_bookings(self) -> None:
        rng = self.rng
        flights = self.rows["flights"]
        anchors = flights[:]  # every flight carries at least one booking
        rng.shuffle(anchors)
        anchors += [rng.choice(flights) for _ in range(N_BOOKINGS - len(anchors))]
        for i, anchor in enumerate(anchors):
            company = anchor["company"]
            legs = self.itinerary(anchor, want_return=rng.random() < 0.55)
            if i < N_NEW_CUSTOMERS:
                booker = self.new_customer(rng.choices(LOCALES, weights=LOCALE_WEIGHTS[company])[0])
            else:  # repeat customers
                booker = rng.randrange(1, len(self.rows["customers"]) + 1)
            bp = self.customer_person[booker]
            if rng.random() < 0.2:
                lead = timedelta(hours=rng.randrange(26, 13 * 24))
            else:
                lead = timedelta(hours=rng.randrange(14 * 24, 100 * 24))
            created = self.created_at(legs, lead)
            n = rng.choices([1, 2, 3, 4], weights=[55, 28, 11, 6])[0]
            travellers: list[tuple[Person, int | None]] = []
            if rng.random() < 0.7:  # the booker travels
                travellers.append((bp, booker))
            family = rng.random() < 0.6
            while len(travellers) < n:
                travellers.append((self.relative(bp) if family else self.person(bp.locale), None))
            self.add_booking(booker, legs, created, travellers)

    # --- subscriptions and token bookings -----------------------------------------------------
    def make_subscriptions(self) -> None:
        rng = self.rng
        customers = sorted(rng.sample(range(1, len(self.rows["customers"]) + 1), 25))
        kinds = ["new"] * 5 + ["terminated"] * 5 + ["active"] * 15
        rng.shuffle(kinds)
        for sid, (cid, kind) in enumerate(zip(customers, kinds), start=1):
            locale = self.customer_person[cid].locale
            country = LOCALE_COUNTRY[locale]
            if country != "GB" and rng.random() < 0.25:
                country = rng.choice(["BG", "IT", "CY"])
            plan = rng.choice(["one_way", "return"])
            currency = "GBP" if country == "GB" else "EUR"
            if kind == "new":  # within the first 14 days at the world date
                start = date(2026, 5, 19) + timedelta(days=rng.randrange(12))
            elif kind == "active":
                start = date(2025, 6, 5) + timedelta(days=rng.randrange(330))
            else:
                start = date(2025, 1, 10) + timedelta(days=rng.randrange(400))
            first, monthly = SUBSCRIPTION_FEES[(plan, currency)]
            self.rows["subscriptions"].append({
                "subscription_id": sid, "customer_id": cid, "plan_country": country, "plan_type": plan,
                "start_date": start, "end_date": add_months(start, 12),
                "first_month_fee": Decimal(first), "monthly_fee": Decimal(monthly), "currency": currency,
                "status": "terminated" if kind == "terminated" else "active",
                "auto_renew": False if kind == "terminated" else rng.random() < 0.7,
                "_kind": kind,
            })
        new = [s for s in self.rows["subscriptions"] if s["_kind"] == "new"]
        active = [s for s in self.rows["subscriptions"] if s["_kind"] == "active"]
        rng.shuffle(active)
        made = 0
        # Some plan countries have no eligible flight in a given world: try further subscribers
        # until 3 new and 9 older subscriptions have a token booking.
        for group, wanted in ((new, 3), (active, 9)):
            done = 0
            for sub in group:
                if done == wanted:
                    break
                if self._token_booking(sub, companion=made % 4 == 1):
                    done += 1
                    made += 1

    def _token_booking(self, sub: dict, companion: bool) -> bool:
        rng = self.rng
        start = datetime.combine(sub["start_date"], datetime.min.time())
        last_booking = WORLD_DATE - timedelta(hours=1)
        if sub["_kind"] == "new":  # booked within the first 14 days of the subscription
            last_booking = min(last_booking, start + timedelta(days=14))

        def token_day(f: dict) -> bool:
            return any(lo <= f["sched_dep"].date() <= hi for lo, hi in TOKEN_DAYS)

        flights = self.rows["flights"]
        one_way: list[list[dict]] = []
        returns: list[list[dict]] = []
        for f in flights:  # outbound leg departs from the plan country
            company_ok = (f["company"] == "uk") == (sub["plan_country"] == "GB")
            if not company_ok or AIRPORT[f["origin"]][2] != sub["plan_country"] or not token_day(f):
                continue
            one_way.append([f])
            for g in flights:
                if (g["company"] == f["company"] and g["origin"] == f["destination"]
                        and g["destination"] == f["origin"] and token_day(g)
                        and f["sched_arr"] + timedelta(hours=12) <= g["sched_dep"] <= f["sched_dep"] + timedelta(days=45)):
                    returns.append([f, g])

        def feasible(itineraries: list[list[dict]]) -> list[tuple[list[dict], datetime]]:
            found = []
            for legs in itineraries:
                latest = min(last_booking, legs[0]["sched_dep"] - timedelta(hours=120))  # >= 5 days ahead
                for g in legs:
                    if g["cancellation_notice_at"] is not None:
                        latest = min(latest, g["cancellation_notice_at"] - timedelta(hours=1))
                if latest - start > timedelta(hours=2):
                    found.append((legs, latest))
            return found

        # A return plan may also book a single flight; its second token then goes unused (terms 6.2).
        # Used only for subscriptions in their first 14 days when no return trip fits (the world has
        # few flights per route); older subscriptions without a return trip are skipped instead.
        if sub["plan_type"] == "return":
            candidates = feasible(returns) or (feasible(one_way) if sub["_kind"] == "new" else [])
        else:
            candidates = feasible(one_way)
        if not candidates:
            return False
        legs, latest = rng.choice(candidates)
        earliest = max(start, latest - timedelta(days=30))  # tokens are used within a monthly cycle
        span = int((latest - earliest).total_seconds() // 60)
        created = minute(earliest + timedelta(minutes=rng.randrange(min(60, span - 1), span)))
        cid = sub["customer_id"]
        bp = self.customer_person[cid]
        travellers: list[tuple[Person, int | None]] = [(bp, cid)]
        if companion:  # tokens are personal: a companion pays a normal fare
            travellers.append((self.relative(bp), None))
        self.add_booking(cid, legs, created, travellers, token_sub=sub["subscription_id"])
        return True

    # --- money --------------------------------------------------------------------------------
    def make_payments_and_wallet(self) -> None:
        rng = self.rng
        bookings = self.rows["bookings"]
        tickets_by_ref: dict[str, list[dict]] = {}
        pax_ref = {p["passenger_id"]: p["booking_ref"] for p in self.rows["passengers"]}
        for t in self.rows["tickets"]:
            tickets_by_ref.setdefault(pax_ref[t["passenger_id"]], []).append(t)
        fare_total = {b["booking_ref"]: sum((t["fare_paid"] for t in tickets_by_ref[b["booking_ref"]]),
                                            Decimal("0.00")) for b in bookings}
        wallet: list[dict] = []
        wallet_part: dict[str, Decimal] = {}

        # partly spent credit: a goodwill credit, part of it used for a later booking
        spenders: set[int] = set()
        candidates = [b for b in bookings if fare_total[b["booking_ref"]] > 40]
        for b in rng.sample(candidates, 8):
            if b["customer_id"] in spenders:
                continue
            spenders.add(b["customer_id"])
            credit = money(rng.choice([25, 30, 40, 50, 60, 75]))
            granted = minute(b["created_at"] - timedelta(days=rng.randrange(15, 250), hours=rng.randrange(24)))
            spent = min(money(float(credit) * rng.uniform(0.3, 0.8)), fare_total[b["booking_ref"]] - 1)
            wallet.append({"customer_id": b["customer_id"], "amount": credit, "currency": b["currency"],
                           "reason": "goodwill", "booking_ref": None, "created_at": granted,
                           "expires_at": datetime.combine(add_months(granted.date(), 12), granted.time())})
            wallet.append({"customer_id": b["customer_id"], "amount": -spent, "currency": b["currency"],
                           "reason": "booking_payment", "booking_ref": b["booking_ref"],
                           "created_at": b["created_at"], "expires_at": None})
            wallet_part[b["booking_ref"]] = spent

        currency_of = {w["customer_id"]: w["currency"] for w in wallet}  # one wallet currency per customer
        for b in bookings:
            currency_of.setdefault(b["customer_id"], b["currency"])
        others = [c for c in sorted(currency_of) if c not in spenders]
        chosen = rng.sample(others, 12)
        expired, unspent = chosen[:6], chosen[6:]
        expired += rng.sample(sorted(spenders), 2)  # some customers also hold an older, expired credit
        for cid in expired:
            granted = datetime(2025, 3, 15, 9, 0) + timedelta(days=rng.randrange(60), minutes=5 * rng.randrange(150))
            wallet.append({"customer_id": cid, "amount": money(rng.choice([15, 20, 30, 45])),
                           "currency": currency_of[cid], "reason": "goodwill", "booking_ref": None,
                           "created_at": granted,
                           "expires_at": datetime.combine(add_months(granted.date(), 12), granted.time())})
        for cid in unspent:
            granted = datetime(2025, 9, 1, 9, 0) + timedelta(days=rng.randrange(260), minutes=5 * rng.randrange(150))
            wallet.append({"customer_id": cid, "amount": money(rng.choice([20, 35, 50, 80])),
                           "currency": currency_of[cid], "reason": "goodwill", "booking_ref": None,
                           "created_at": granted,
                           "expires_at": datetime.combine(add_months(granted.date(), 12), granted.time())})
        wallet.sort(key=lambda w: (w["created_at"], w["customer_id"], w["amount"]))
        for i, w in enumerate(wallet, start=1):
            self.rows["wallet_transactions"].append({"wallet_tx_id": i, **w})

        payments: list[dict] = []
        for b in bookings:
            ref, total = b["booking_ref"], fare_total[b["booking_ref"]]
            from_wallet = wallet_part.get(ref, Decimal("0.00"))
            base = {"booking_ref": ref, "kind": "charge", "currency": b["currency"], "item": "fare",
                    "created_at": b["created_at"]}
            if from_wallet:
                payments.append({**base, "method": "wallet", "amount": from_wallet})
            if total - from_wallet > 0:  # an all-token booking has no fare to pay
                payments.append({**base, "method": "card", "amount": total - from_wallet})
        ticket_ref = {t["ticket_id"]: pax_ref[t["passenger_id"]] for t in self.rows["tickets"]}
        currency_by_ref = {b["booking_ref"]: b["currency"] for b in bookings}
        for a in self.rows["ancillaries"]:
            ref = ticket_ref[a["ticket_id"]]
            payments.append({"booking_ref": ref, "kind": "charge", "method": "card", "amount": a["price"],
                             "currency": currency_by_ref[ref], "item": a.pop("_item"),
                             "created_at": a["created_at"]})
        payments.sort(key=lambda p: (p["created_at"], p["booking_ref"], p["item"], p["method"]))
        for i, p in enumerate(payments, start=1):
            self.rows["payments"].append({"payment_id": i, **p})

    # --- compensation claims already filed ------------------------------------------------------
    def make_claims(self) -> None:
        """A few claims already on file, on clear-cut flights: departure from an EU or UK airport,
        at most 3,500 km, internal cause, arrival delay of 3 h or more or a cancellation announced
        less than 14 days ahead. One rejected claim on a flight with an external cause."""
        rng = self.rng

        def delay_min(f: dict) -> float:
            return (f["actual_arr"] - f["sched_arr"]).total_seconds() / 60 if f["actual_arr"] else 0

        def eligible(f: dict, internal: bool) -> bool:
            if f["sched_dep"] >= WORLD_DATE or airport_area(f["origin"]) == "other":
                return False
            if distance_km(f["origin"], f["destination"]) > 3500 or f["disruption_cause"] is None:
                return False
            if (f["disruption_cause"] in ("technical", "crew_shortage")) != internal:
                return False
            if f["status"] == "cancelled":
                return f["sched_dep"] - f["cancellation_notice_at"] < timedelta(days=14)
            return delay_min(f) >= 180

        pax_by_ref: dict[str, list[dict]] = {}
        for p in self.rows["passengers"]:
            pax_by_ref.setdefault(p["booking_ref"], []).append(p)
        refs_on: dict[int, list[str]] = {}
        for ref, legs in self.booking_legs.items():
            for fid in legs:
                refs_on.setdefault(fid, []).append(ref)

        def regime_of(f: dict) -> str:
            return "eu261" if airport_area(f["origin"]) == "eu" else "uk261"

        # (internal cause?, status, preferred regime); a paid claim is on an older flight
        plan = [(True, "filed", "uk261"), (True, "filed", "eu261"), (True, "filed", None),
                (True, "paid", None), (False, "rejected", None)]
        used: set[int] = set()
        claims = []
        for internal, status, prefer in plan:
            options = [f for f in self.rows["flights"] if eligible(f, internal) and f["flight_id"] not in used
                       and refs_on.get(f["flight_id"])]
            if status == "paid":
                options = [f for f in options if f["sched_dep"] < WORLD_DATE - timedelta(days=21)] or options
            options = [f for f in options if regime_of(f) == prefer] or options
            f = rng.choice(options)
            used.add(f["flight_id"])
            ref = rng.choice(sorted(refs_on[f["flight_id"]]))
            regime = regime_of(f)
            short = distance_km(f["origin"], f["destination"]) <= 1500
            amount = {"eu261": ("250.00", "400.00"), "uk261": ("220.00", "350.00")}[regime][0 if short else 1]
            happened = f["actual_arr"] or f["sched_dep"]
            span = min(timedelta(days=12), WORLD_DATE - timedelta(hours=2) - happened)
            filed = minute(happened + timedelta(minutes=rng.randrange(60, int(span.total_seconds() // 60))))
            for p in pax_by_ref[ref][:2]:  # the booker claims for up to two passengers
                claims.append({"booking_ref": ref, "passenger_id": p["passenger_id"], "flight_id": f["flight_id"],
                               "regime": regime, "amount": Decimal(amount),
                               "currency": "EUR" if regime == "eu261" else "GBP", "status": status,
                               "created_at": filed})
        claims.sort(key=lambda c: (c["created_at"], c["passenger_id"]))
        for i, c in enumerate(claims, start=1):
            self.rows["compensation_claims"].append({"claim_id": i, **c})


def generate(out_dir: Path = SEED_DIR, fees_path: Path = FEES_PATH) -> dict[str, int]:
    """Build the base world and write one CSV per table. Returns row counts per table."""
    rng = random.Random(SEED)
    fakers = {}
    for i, locale in enumerate(LOCALES):
        fk = Faker(locale)
        fk.seed_instance(SEED + i)
        fakers[locale] = fk
    w = World(rng=rng, fakers=fakers, fees=load_fees(fees_path))
    w.rows["companies"] = [dict(c) for c in COMPANIES]
    w.rows["airports"] = [dict(zip(TABLES["airports"], a)) for a in AIRPORTS]
    w.make_flights()
    w.make_bookings()
    w.make_subscriptions()
    w.make_payments_and_wallet()
    w.make_claims()
    for s in w.rows["subscriptions"]:
        s.pop("_kind")
    w.rows["bookings"].sort(key=lambda b: b["booking_ref"])
    w.rows["airports"].sort(key=lambda a: a["iata"])
    w.rows["companies"].sort(key=lambda c: c["company"])
    out_dir.mkdir(parents=True, exist_ok=True)
    for table, columns in TABLES.items():
        write_csv(out_dir / f"{table}.csv", columns, w.rows[table])
    return {t: len(r) for t, r in w.rows.items()}


def fmt(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        return f"{value:.2f}"
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(columns)
        for row in rows:
            writer.writerow([fmt(row[c]) for c in columns])
