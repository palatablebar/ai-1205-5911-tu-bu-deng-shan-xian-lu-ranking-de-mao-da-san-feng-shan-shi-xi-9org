"""Service facade for evening daylight-window feasibility filtering."""

from __future__ import annotations

from trail_hiking_rank.core import load_json_config
from trail_hiking_rank.daylight_window_filter.contracts import DaylightWindowBatch
from trail_hiking_rank.daylight_window_filter.daylight_filter import (
    estimate_hiking_hours,
    filter_daylight_window,
)
from trail_hiking_rank.storm_closure_decay.contracts import DecayedScoredRoute


class DaylightWindowFilterService:
    """Removes trails that cannot be completed before sunset when hiker departs in the evening."""

    def __init__(self) -> None:
        defaults = load_json_config("configs/trail_defaults.json").get("daylight_window", {})
        self.evening_departure_hour = float(defaults.get("evening_departure_hour", 16.0))
        self.rest_minutes_per_hour = float(defaults.get("rest_minutes_per_hour", 6.0))

    def estimate_duration_hours(self, distance_km: float, cumulative_climb_m: float, fitness_level: str) -> float:
        """Expose Naismith-style duration estimation for callers and diagnostics."""
        return estimate_hiking_hours(
            distance_km=distance_km,
            cumulative_climb_m=cumulative_climb_m,
            fitness_level=fitness_level,
            rest_minutes_per_hour=self.rest_minutes_per_hour,
        )

    def filter_routes(
        self,
        survivors: list[DecayedScoredRoute] | tuple[DecayedScoredRoute, ...],
        reference_time: str,
        fitness_level: str,
        departure_time: str | None = None,
        sunset_time: str | None = None,
    ) -> DaylightWindowBatch:
        """Filter decayed survivors against the available daylight window of an evening departure."""
        return filter_daylight_window(
            survivors=survivors,
            reference_time=reference_time,
            fitness_level=fitness_level,
            departure_time=departure_time,
            sunset_time=sunset_time,
            evening_departure_hour=self.evening_departure_hour,
            rest_minutes_per_hour=self.rest_minutes_per_hour,
        )
