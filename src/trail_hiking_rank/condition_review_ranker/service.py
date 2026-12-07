"""Service facade for road-condition re-survey penalties and long-route protection."""

from __future__ import annotations

from typing import Sequence

from trail_hiking_rank.condition_review_ranker.condition_review import review_route_conditions
from trail_hiking_rank.condition_review_ranker.contracts import ConditionReviewBatch
from trail_hiking_rank.core import load_json_config
from trail_hiking_rank.trail_effort_ranker.contracts import EffortScoredRoute


class ConditionReviewService:
    """Down-ranks stale or post-storm un-re-surveyed trails while protecting classic long routes."""

    def __init__(self) -> None:
        defaults = load_json_config("configs/trail_defaults.json").get("condition_review", {})
        self.long_route_distance_km = float(defaults.get("long_route_distance_km", 25.0))
        self.stale_survey_ttl_hours = float(defaults.get("stale_survey_ttl_hours", 48.0))
        self.stale_penalty_factor = float(defaults.get("stale_penalty_factor", 0.92))
        self.storm_penalty_factor = float(defaults.get("storm_penalty_factor", 0.78))
        self.long_route_penalty_share = float(defaults.get("long_route_penalty_share", 0.25))
        self.combined_factor_floor = float(defaults.get("combined_factor_floor", 0.6))

    def review_conditions(
        self,
        scored_routes: Sequence[EffortScoredRoute],
        reference_time: str = "2026-12-05T12:00:00Z",
    ) -> ConditionReviewBatch:
        """Re-rank candidates by applying re-survey condition penalties to calibrated scores."""
        return review_route_conditions(
            scored_routes=scored_routes,
            reference_time=reference_time,
            long_route_distance_km=self.long_route_distance_km,
            stale_survey_ttl_hours=self.stale_survey_ttl_hours,
            stale_penalty_factor=self.stale_penalty_factor,
            storm_penalty_factor=self.storm_penalty_factor,
            long_route_penalty_share=self.long_route_penalty_share,
            combined_factor_floor=self.combined_factor_floor,
        )
