"""Unit tests for daylight_window_filter: Naismith estimation and evening sunset feasibility."""

from __future__ import annotations

import unittest

from trail_hiking_rank.daylight_window_filter import (
    DAYLIGHT_FEASIBLE,
    DAYLIGHT_INFEASIBLE,
    DAYLIGHT_NOT_EVALUATED,
    DaylightWindowFilterService,
)
from trail_hiking_rank.route_signal_extractor import RouteSignalExtractorService
from trail_hiking_rank.storm_closure_decay import StormClosureDecayService
from trail_hiking_rank.trail_effort_ranker import HikerQueryContext, TrailEffortRankerService


class TestDaylightWindowFilter(unittest.TestCase):
    """Independent unit tests for duration estimation and sunset-based board removal."""

    def setUp(self) -> None:
        self.extractor = RouteSignalExtractorService()
        self.ranker = TrailEffortRankerService()
        self.closure = StormClosureDecayService()
        self.service = DaylightWindowFilterService()
        self.query = HikerQueryContext(query_id="Q-DAY", query_text="傍晚短途徒步", top_k=8)
        self.reference_time = "2026-12-05T15:30:00Z"

    def _survivors(self, routes):
        batch = self.extractor.extract_batch(routes, requested_k=len(routes))
        scored = self.ranker.score_candidates(batch.candidates, self.query).scored_routes
        return self.closure.evaluate_routes(scored, reference_time=self.reference_time).survivors

    def test_estimated_hours_grow_with_distance_and_climb(self) -> None:
        """Longer distance and more climb both increase the Naismith-style duration estimate."""
        base = self.service.estimate_duration_hours(10.0, 400.0, "intermediate")
        farther = self.service.estimate_duration_hours(18.0, 400.0, "intermediate")
        steeper = self.service.estimate_duration_hours(10.0, 900.0, "intermediate")
        self.assertGreater(farther, base)
        self.assertGreater(steeper, base)

    def test_higher_fitness_level_finishes_faster(self) -> None:
        """Advanced hikers get a shorter estimate than beginners on the same route."""
        beginner = self.service.estimate_duration_hours(16.0, 700.0, "beginner")
        advanced = self.service.estimate_duration_hours(16.0, 700.0, "advanced")
        self.assertLess(advanced, beginner)

    def test_unknown_fitness_level_falls_back_to_intermediate(self) -> None:
        """An unrecognized fitness tier safely defaults to intermediate pace."""
        unknown = self.service.estimate_duration_hours(12.0, 500.0, "olympic")
        intermediate = self.service.estimate_duration_hours(12.0, 500.0, "intermediate")
        self.assertEqual(unknown, intermediate)

    def test_inactive_without_sunset_window_keeps_all_routes(self) -> None:
        """When no departure/sunset window is supplied the filter stays inactive and removes nothing."""
        survivors = self._survivors(
            [
                {"trail_id": "T1", "terrain": "coastline", "distance_km": 8.0, "cumulative_climb_m": 200},
                {"trail_id": "T2", "terrain": "alpine_meadow", "distance_km": 30.0, "cumulative_climb_m": 1600},
            ]
        )
        batch = self.service.filter_routes(
            survivors, reference_time=self.reference_time, fitness_level="intermediate"
        )
        self.assertFalse(batch.active)
        self.assertEqual(len(batch.eliminated), 0)
        self.assertEqual(len(batch.survivors), 2)
        self.assertTrue(all(s.feasibility_state == DAYLIGHT_NOT_EVALUATED for s in batch.survivors))

    def test_routes_exceeding_window_are_removed_from_board(self) -> None:
        """Evening departure moves routes that cannot finish before sunset out of the board."""
        routes = [
            {"trail_id": "T-SHORT", "terrain": "coastline", "distance_km": 8.0, "cumulative_climb_m": 200},
            {"trail_id": "T-LONG", "terrain": "alpine_meadow", "distance_km": 30.0, "cumulative_climb_m": 1600},
        ]
        survivors = self._survivors(routes)
        batch = self.service.filter_routes(
            survivors,
            reference_time=self.reference_time,
            fitness_level="intermediate",
            departure_time="2026-12-05T15:30:00Z",
            sunset_time="2026-12-05T18:30:00Z",  # 3-hour window
        )
        self.assertTrue(batch.active)
        survivor_ids = {s.decayed_route.scored_route.signal.trail_id for s in batch.survivors}
        eliminated_ids = {e.trail_id for e in batch.eliminated}
        self.assertIn("T-SHORT", survivor_ids)
        self.assertNotIn("T-LONG", survivor_ids)
        self.assertEqual(eliminated_ids, {"T-LONG"})
        long_elim = batch.eliminated[0]
        self.assertEqual(long_elim.action, DAYLIGHT_INFEASIBLE)
        self.assertGreater(long_elim.estimated_hours, long_elim.available_daylight_hours)
        self.assertTrue(all(s.feasibility_state == DAYLIGHT_FEASIBLE for s in batch.survivors))

    def test_feasible_route_carries_non_negative_slack(self) -> None:
        """A surviving route finishes before sunset and reports a non-negative daylight slack."""
        survivors = self._survivors(
            [{"trail_id": "T-OK", "terrain": "coastline", "distance_km": 8.0, "cumulative_climb_m": 200}]
        )
        batch = self.service.filter_routes(
            survivors,
            reference_time=self.reference_time,
            fitness_level="intermediate",
            departure_time="2026-12-05T14:00:00Z",
            sunset_time="2026-12-05T19:00:00Z",
        )
        self.assertEqual(len(batch.survivors), 1)
        self.assertGreaterEqual(batch.survivors[0].daylight_slack_hours, 0.0)

    def test_sunset_before_departure_deactivates_filter(self) -> None:
        """A sunset earlier than departure is treated as an invalid window, so nothing is removed."""
        survivors = self._survivors(
            [{"trail_id": "T1", "terrain": "forest_trail", "distance_km": 12.0, "cumulative_climb_m": 400}]
        )
        batch = self.service.filter_routes(
            survivors,
            reference_time=self.reference_time,
            fitness_level="intermediate",
            departure_time="2026-12-05T19:00:00Z",
            sunset_time="2026-12-05T17:00:00Z",
        )
        self.assertFalse(batch.active)
        self.assertEqual(len(batch.eliminated), 0)

    def test_malformed_timestamps_deactivate_safely(self) -> None:
        """Malformed departure/sunset timestamps never crash and simply leave the filter inactive."""
        survivors = self._survivors(
            [{"trail_id": "T1", "terrain": "forest_trail", "distance_km": 12.0, "cumulative_climb_m": 400}]
        )
        batch = self.service.filter_routes(
            survivors,
            reference_time=self.reference_time,
            fitness_level="intermediate",
            departure_time="bad-ts",
            sunset_time="also-bad",
        )
        self.assertFalse(batch.active)
        self.assertEqual(len(batch.survivors), 1)


if __name__ == "__main__":
    unittest.main()
