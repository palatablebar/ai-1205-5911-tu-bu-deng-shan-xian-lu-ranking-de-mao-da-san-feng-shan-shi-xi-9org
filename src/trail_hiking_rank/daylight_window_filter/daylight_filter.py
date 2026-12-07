"""Naismith-style duration estimation and sunset feasibility filtering for evening departures."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Sequence

from trail_hiking_rank.daylight_window_filter.contracts import (
    DAYLIGHT_FEASIBLE,
    DAYLIGHT_INFEASIBLE,
    DAYLIGHT_NOT_EVALUATED,
    DaylightEliminationRecord,
    DaylightFeasibleRoute,
    DaylightWindowBatch,
)
from trail_hiking_rank.storm_closure_decay.contracts import DecayedScoredRoute


# Average moving speed (km/h) and climb minutes per 100 m by hiker fitness tier.
_FITNESS_PACE: dict[str, tuple[float, float]] = {
    "beginner": (3.2, 13.0),
    "intermediate": (4.0, 10.0),
    "advanced": (4.8, 8.0),
}

_DEFAULT_EVENING_DEPARTURE_HOUR = 16.0


def parse_utc_timestamp(raw_ts: Any) -> datetime | None:
    """Safely parse ISO-8601 UTC timestamps, returning None for malformed or missing strings."""
    if not isinstance(raw_ts, str):
        return None
    cleaned = raw_ts.strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def estimate_hiking_hours(
    distance_km: float,
    cumulative_climb_m: float,
    fitness_level: str,
    rest_minutes_per_hour: float = 6.0,
) -> float:
    """Estimate total hiking time from distance and climb via a Naismith-style rule plus rest buffer."""
    speed_kmh, climb_min_per_100m = _FITNESS_PACE.get(
        str(fitness_level).strip().lower(), _FITNESS_PACE["intermediate"]
    )
    safe_speed = max(0.5, float(speed_kmh))
    moving_hours = max(0.0, float(distance_km)) / safe_speed
    climb_hours = max(0.0, float(cumulative_climb_m)) / 100.0 * climb_min_per_100m / 60.0
    base_hours = moving_hours + climb_hours
    return round(base_hours * (1.0 + max(0.0, rest_minutes_per_hour) / 60.0), 4)


def resolve_window(
    query_departure_time: str | None,
    query_sunset_time: str | None,
    reference_time: str,
    evening_departure_hour: float,
) -> tuple[bool, datetime | None, datetime | None, str, str]:
    """Decide whether the daylight filter is active and resolve departure/sunset timestamps.

    The filter activates only when both departure and sunset timestamps are present and the
    sunset still lies ahead. Evening reference times without an explicit sunset cannot bound
    the window, so the filter stays inactive rather than guessing daylight length.
    """
    ref_dt = parse_utc_timestamp(reference_time)
    departure_dt = parse_utc_timestamp(query_departure_time) if query_departure_time else None
    sunset_dt = parse_utc_timestamp(query_sunset_time) if query_sunset_time else None

    dep_label = query_departure_time or reference_time
    sunset_label = query_sunset_time or ""
    effective_departure = departure_dt or ref_dt

    if effective_departure is None or sunset_dt is None:
        return False, effective_departure, None, dep_label, sunset_label
    if sunset_dt <= effective_departure:
        return False, effective_departure, sunset_dt, dep_label, sunset_label

    if departure_dt is not None:
        return True, effective_departure, sunset_dt, dep_label, sunset_label

    # Implicit "depart now" path: active only for evening reference-time requests.
    ref_hour = ref_dt.hour + ref_dt.minute / 60.0 if ref_dt is not None else 0.0
    if ref_hour >= float(evening_departure_hour):
        return True, effective_departure, sunset_dt, dep_label, sunset_label
    return False, effective_departure, sunset_dt, dep_label, sunset_label


def filter_daylight_window(
    survivors: Sequence[DecayedScoredRoute],
    reference_time: str,
    fitness_level: str,
    departure_time: str | None = None,
    sunset_time: str | None = None,
    evening_departure_hour: float = _DEFAULT_EVENING_DEPARTURE_HOUR,
    rest_minutes_per_hour: float = 6.0,
) -> DaylightWindowBatch:
    """Estimate hiking duration per route and drop those that cannot finish before sunset."""
    active, departure_dt, sunset_dt, dep_label, sunset_label = resolve_window(
        query_departure_time=departure_time,
        query_sunset_time=sunset_time,
        reference_time=reference_time,
        evening_departure_hour=evening_departure_hour,
    )

    if not active or departure_dt is None or sunset_dt is None:
        return DaylightWindowBatch(
            active=False,
            reference_time=reference_time,
            departure_time=dep_label,
            sunset_time=sunset_label,
            evening_departure_hour=float(evening_departure_hour),
            fitness_level=fitness_level,
            survivors=tuple(
                DaylightFeasibleRoute(
                    decayed_route=route,
                    estimated_hours=estimate_hiking_hours(
                        route.scored_route.signal.distance_km,
                        route.scored_route.signal.cumulative_climb_m,
                        fitness_level,
                        rest_minutes_per_hour=rest_minutes_per_hour,
                    ),
                    available_daylight_hours=0.0,
                    daylight_slack_hours=0.0,
                    feasibility_state=DAYLIGHT_NOT_EVALUATED,
                )
                for route in survivors
            ),
            eliminated=(),
        )

    available_hours = max(0.0, (sunset_dt - departure_dt).total_seconds() / 3600.0)
    feasible: list[DaylightFeasibleRoute] = []
    eliminated: list[DaylightEliminationRecord] = []
    for route in survivors:
        sig = route.scored_route.signal
        estimated = estimate_hiking_hours(
            sig.distance_km,
            sig.cumulative_climb_m,
            fitness_level,
            rest_minutes_per_hour=rest_minutes_per_hour,
        )
        slack = round(available_hours - estimated, 4)
        if estimated <= available_hours:
            feasible.append(
                DaylightFeasibleRoute(
                    decayed_route=route,
                    estimated_hours=estimated,
                    available_daylight_hours=round(available_hours, 4),
                    daylight_slack_hours=slack,
                    feasibility_state=DAYLIGHT_FEASIBLE,
                )
            )
        else:
            eliminated.append(
                DaylightEliminationRecord(
                    trail_id=sig.trail_id,
                    name=sig.name,
                    region=sig.region,
                    estimated_hours=estimated,
                    available_daylight_hours=round(available_hours, 4),
                    action=DAYLIGHT_INFEASIBLE,
                    reason=(
                        f"estimated_hours={estimated:.2f} exceeds daylight_window={available_hours:.2f} "
                        f"before sunset {sunset_label}"
                    ),
                )
            )

    return DaylightWindowBatch(
        active=True,
        reference_time=reference_time,
        departure_time=dep_label,
        sunset_time=sunset_label,
        evening_departure_hour=float(evening_departure_hour),
        fitness_level=fitness_level,
        survivors=tuple(feasible),
        eliminated=tuple(eliminated),
    )
