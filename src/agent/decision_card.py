"""Decision cards: what a rider sees when the agent pauses for a human decision. Pure code.

The rider's trip and policy decision determine which routes an answer can authorize.
The model never writes a card.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from typing import Any

from kb.load import station
from policy import Decision, RankedOption, Trip

DECISION_FLAGS = ("after_dark", "last_train")


def case_key(station_abbr: str, elevator: str, condition: str) -> str:
    return f"{station_abbr.upper()}|{elevator}|{condition}"


def decision_flags(decision: Decision) -> list[str]:
    """Flags that make this a rider decision rather than an automatic plan."""
    return [f for f in DECISION_FLAGS if decision.flags.get(f) is True]


def rider_option(decision: Decision, answer: str) -> RankedOption | None:
    """Resolve the card's two choices against the feasible options in code."""
    if answer == "accept":
        target = decision.top_option
    elif answer == "decline" and decision.top_option not in (None, "mitigation_trip"):
        target = "mitigation_trip"
    else:
        return None
    return next((o for o in decision.ranked_options if o.option == target and o.feasible), None)


def decision_key(decision: Decision, trip: Trip) -> str:
    """Remember a choice only for the same outage snapshot, trip, flags and offered routes."""
    key = case_key(decision.station, decision.elevator, decision.condition)
    flags = decision_flags(decision)
    if not flags:
        return key
    # Older station-only keys cannot authorize a new card. The same key
    # scopes the answer in both SDK state and the rider's preferences.
    choices = [rider_option(decision, answer) for answer in ("accept", "decline")]
    scope = {
        "trip": {**asdict(trip), "needs": sorted(trip.needs)},
        "checked_at": decision.flags.get("checked_at"),
        "flags": flags,
        "affected": decision.affected,
        "choices": [asdict(option) if option else None for option in choices],
    }
    fingerprint = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
    return f"{key}|{fingerprint}"


def build_card(decision: Decision, trip: Trip) -> dict[str, Any]:
    record = station(decision.station) or {}
    top = rider_option(decision, "accept")
    fallback = rider_option(decision, "decline")
    rejected = [
        {"option": o.option, "reason": o.reason or "ranked below the recommended option"}
        for o in decision.ranked_options
        if o.option != decision.top_option
    ]
    return {
        "case_key": decision_key(decision, trip),
        "station": decision.station,
        "station_name": record.get("name", decision.station),
        "elevator": decision.elevator,
        "condition": decision.condition,
        "bart_option": (decision.documented_option or {}).get("text"),
        "recommended": decision.top_option,
        "recommended_text": top.text if top else None,
        "decline_option": fallback.option if fallback else None,
        "decline_text": fallback.text if fallback else None,
        "added_minutes": top.added_minutes if top else None,
        "minutes_basis": top.minutes_basis if top else None,
        "flags": decision_flags(decision),
        "source_url": record.get("source_url"),
        "scraped_at": record.get("scraped_at"),
        "rejected_options": rejected,
        "question": (
            "Accept the recommended option, or decline for instructions on asking the Station Agent "
            "about a Mitigation Trip?"
            if fallback
            else "Accept the recommended option, or decline to receive no route?"
        ),
    }
