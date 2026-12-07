"""Typed contracts for trail-condition review, re-survey penalties, and long-route protection."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from trail_hiking_rank.trail_effort_ranker.contracts import EffortScoredRoute


# Trail-condition states surfaced to the ranking pipeline and audit log.
CONDITION_FRESH = "FRESH"
CONDITION_STALE = "STALE_SURVEY"
CONDITION_STORM_UNSURVEYED = "STORM_AFTER_SURVEY"
CONDITION_NEVER_SURVEYED = "NEVER_SURVEYED"


@dataclass(frozen=True)
class ConditionReviewedRoute:
    """Scored route annotated with a road-condition multiplier and the reasons behind it."""

    scored_route: EffortScoredRoute
    condition_state: str
    condition_factor: float
    condition_score: float
    penalty_reasons: tuple[str, ...] = field(default_factory=tuple)
    survey_age_hours: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """Serialize condition-reviewed trail candidate into a JSON-safe dictionary."""
        base = self.scored_route.to_dict()
        base.update(
            {
                "condition_state": self.condition_state,
                "condition_factor": self.condition_factor,
                "condition_score": self.condition_score,
                "penalty_reasons": list(self.penalty_reasons),
                "survey_age_hours": round(self.survey_age_hours, 2),
                "last_surveyed_at": self.scored_route.signal.last_surveyed_at,
                "storm_after_survey": self.scored_route.signal.storm_after_survey,
            }
        )
        return base


@dataclass(frozen=True)
class ConditionReviewBatch:
    """Output of condition review preserving every candidate with its re-survey penalty trace."""

    reference_time: str
    long_route_distance_km: float
    stale_survey_ttl_hours: float
    reviewed_routes: tuple[ConditionReviewedRoute, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize condition review batch into a JSON-safe dictionary."""
        return {
            "reference_time": self.reference_time,
            "long_route_distance_km": self.long_route_distance_km,
            "stale_survey_ttl_hours": self.stale_survey_ttl_hours,
            "reviewed_count": len(self.reviewed_routes),
            "penalized_count": sum(1 for item in self.reviewed_routes if item.condition_factor < 1.0),
            "reviewed_routes": [item.to_dict() for item in self.reviewed_routes],
        }
