"""Road-condition re-survey penalties with long-route protection against burying classic trails."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Sequence

from trail_hiking_rank.condition_review_ranker.contracts import (
    CONDITION_FRESH,
    CONDITION_NEVER_SURVEYED,
    CONDITION_STALE,
    CONDITION_STORM_UNSURVEYED,
    ConditionReviewBatch,
    ConditionReviewedRoute,
)
from trail_hiking_rank.trail_effort_ranker.contracts import EffortScoredRoute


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


def compute_survey_age_hours(last_surveyed_at: str, reference_time: str) -> float | None:
    """Return hours elapsed since the latest re-survey; None when no valid survey timestamp exists."""
    surveyed_dt = parse_utc_timestamp(last_surveyed_at)
    ref_dt = parse_utc_timestamp(reference_time)
    if surveyed_dt is None or ref_dt is None:
        return None
    return max(0.0, (ref_dt - surveyed_dt).total_seconds() / 3600.0)


def is_long_route(signal_distance_km: float, long_route_distance_km: float) -> bool:
    """Flag long-distance classic routes that deserve a softer penalty to stay discoverable."""
    return float(signal_distance_km) >= float(long_route_distance_km)


def resolve_condition_state(
    storm_after_survey: bool,
    survey_age_hours: float | None,
    stale_survey_ttl_hours: float,
) -> str:
    """Deterministically classify the road-condition freshness state of one trail."""
    if storm_after_survey:
        return CONDITION_STORM_UNSURVEYED
    if survey_age_hours is None:
        return CONDITION_NEVER_SURVEYED
    if survey_age_hours > float(stale_survey_ttl_hours):
        return CONDITION_STALE
    return CONDITION_FRESH


def compute_condition_factor(
    condition_state: str,
    long_route: bool,
    stale_penalty_factor: float,
    storm_penalty_factor: float,
    long_route_penalty_share: float,
    combined_factor_floor: float,
) -> tuple[float, tuple[str, ...]]:
    """Compute the multiplicative condition penalty, softened for long classic routes.

    ``long_route_penalty_share`` is the fraction of the base penalty that a long classic
    route still takes (e.g. 0.25 means it absorbs only a quarter of the down-rank). This keeps
    un-re-surveyed long routes from being crushed so deep that classic lines disappear from the
    board, while they still rank below freshly surveyed peers so hikers do not underestimate
    post-storm risk. The factor never drops below ``combined_factor_floor``.
    """
    base_factor = 1.0
    reasons: list[str] = []
    if condition_state == CONDITION_STALE:
        base_factor = stale_penalty_factor
        reasons.append("stale_survey_beyond_ttl")
    elif condition_state in (CONDITION_STORM_UNSURVEYED, CONDITION_NEVER_SURVEYED):
        base_factor = storm_penalty_factor
        reasons.append(
            "storm_after_survey_not_resurveyed"
            if condition_state == CONDITION_STORM_UNSURVEYED
            else "survey_record_missing"
        )
    else:
        return 1.0, ()

    factor = base_factor
    if long_route:
        factor = 1.0 - ((1.0 - base_factor) * long_route_penalty_share)
        reasons.append("long_route_classic_relief")

    factor = max(combined_factor_floor, min(1.0, factor))
    return round(factor, 4), tuple(reasons)


def review_route_conditions(
    scored_routes: Sequence[EffortScoredRoute],
    reference_time: str,
    long_route_distance_km: float = 25.0,
    stale_survey_ttl_hours: float = 48.0,
    stale_penalty_factor: float = 0.92,
    storm_penalty_factor: float = 0.78,
    long_route_penalty_share: float = 0.25,
    combined_factor_floor: float = 0.6,
) -> ConditionReviewBatch:
    """Apply road-condition penalties and re-rank candidates; a fresh re-survey clears old penalties."""
    reviewed: list[ConditionReviewedRoute] = []
    for route in scored_routes:
        signal = route.signal
        survey_age = compute_survey_age_hours(signal.last_surveyed_at, reference_time)
        long_route = is_long_route(signal.distance_km, long_route_distance_km)
        state = resolve_condition_state(
            storm_after_survey=signal.storm_after_survey,
            survey_age_hours=survey_age,
            stale_survey_ttl_hours=stale_survey_ttl_hours,
        )
        factor, reasons = compute_condition_factor(
            condition_state=state,
            long_route=long_route,
            stale_penalty_factor=stale_penalty_factor,
            storm_penalty_factor=storm_penalty_factor,
            long_route_penalty_share=long_route_penalty_share,
            combined_factor_floor=combined_factor_floor,
        )
        condition_score = round(route.calibrated_prob * factor, 6)
        reviewed.append(
            ConditionReviewedRoute(
                scored_route=route,
                condition_state=state,
                condition_factor=factor,
                condition_score=condition_score,
                penalty_reasons=tuple(reasons),
                survey_age_hours=survey_age if survey_age is not None else -1.0,
            )
        )

    reviewed.sort(
        key=lambda item: (
            -item.condition_score,
            -item.scored_route.raw_logit,
            item.scored_route.signal.trail_id,
        )
    )
    return ConditionReviewBatch(
        reference_time=reference_time,
        long_route_distance_km=float(long_route_distance_km),
        stale_survey_ttl_hours=float(stale_survey_ttl_hours),
        reviewed_routes=tuple(reviewed),
    )
