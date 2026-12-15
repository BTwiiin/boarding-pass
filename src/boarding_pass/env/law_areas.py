"""Which passenger-rights area a country belongs to. TEST-SIDE KNOWLEDGE ONLY.

This is a legal classification, not a fact an airline system stores, so it is not in the database.
It is used by the seed generator (to build the route mix and the pre-filed claims), by the checks and
the coverage report, and later by the grader. Tools, prompts and anything else the agent sees must
never import it: the agent has to work out which law applies from the documents.

Country codes are ISO 3166 alpha-2. The code alone decides the area only for places where EU law
applies to the whole country as coded; airports in overseas countries and territories, Gibraltar,
the Faroe Islands and similar places must not be added to the seed. EU outermost regions (e.g. the
Canary Islands, coded ES) are part of the EU and are fine.
"""

from __future__ import annotations

from typing import Literal

EU_MEMBER_STATES = frozenset({
    "AT", "BE", "BG", "CY", "CZ", "DE", "DK", "EE", "ES", "FI", "FR", "GR", "HR", "HU", "IE", "IT",
    "LT", "LU", "LV", "MT", "NL", "PL", "PT", "RO", "SE", "SI", "SK",
})
# EU261 applies in the 27 member states and, by agreement, in Iceland, Norway and Switzerland.
EU261_COUNTRIES = EU_MEMBER_STATES | {"IS", "NO", "CH"}
UK_COUNTRIES = frozenset({"GB"})

Area = Literal["eu", "uk", "other"]


def area(country: str) -> Area:
    """'eu' where EU261 applies, 'uk' for the United Kingdom, 'other' elsewhere."""
    if country in EU261_COUNTRIES:
        return "eu"
    if country in UK_COUNTRIES:
        return "uk"
    return "other"
