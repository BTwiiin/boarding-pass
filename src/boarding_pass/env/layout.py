"""Where the base world lives and the column order of every table.

Kept apart from seed.py so that the world loader, the tools and the task code can use it without
importing seed.py (which uses the test-side law_areas module).
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SEED_DIR = REPO_ROOT / "data" / "seed"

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
