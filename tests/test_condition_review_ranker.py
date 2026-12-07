"""Unit tests for condition_review_ranker: stale surveys, post-storm penalties, and long-route relief."""

from __future__ import annotations

import unittest

from trail_hiking_rank.condition_review_ranker import (
    CONDITION_FRESH,
    CONDITION_NEVER_SURVEYED,
    CONDITION_STALE,
    CONDITION_STORM_UNSURVEYED,
    ConditionReviewService,
)
from trail_hiking_rank.route_signal_extractor import RouteSignalExtractorService
from trail_hiking_rank.trail_effort_ranker import HikerQueryContext, TrailEffortRankerService


class TestConditionReviewRanker(unittest.TestCase):
    """Independent unit tests for road-condition re-survey penalties and classic-route protection."""

    def setUp(self) -> None:
        self.extractor = RouteSignalExtractorService()
        self.ranker = TrailEffortRankerService()
        self.service = ConditionReviewService()
        self.reference_time = "2026-12-05T12:00:00Z"
        self.query = HikerQueryContext(query_id="Q-COND", query_text="周末高山徒步", top_k=8)

    def _scored(self, routes):
        batch = self.extractor.extract_batch(routes, requested_k=len(routes))
        return self.ranker.score_candidates(batch.candidates, self.query).scored_routes

    def test_fresh_survey_within_ttl_keeps_full_factor(self) -> None:
        """A trail surveyed inside the 48h TTL with no post-storm flag stays FRESH at factor 1.0."""
        scored = self._scored(
            [
                {
                    "trail_id": "TRL-FRESH",
                    "terrain": "forest_trail",
                    "distance_km": 14.0,
                    "cumulative_climb_m": 500,
                    "last_surveyed_at": "2026-12-04T12:00:00Z",
                    "storm_after_survey": False,
                }
            ]
        )
        batch = self.service.review_conditions(scored, reference_time=self.reference_time)
        self.assertEqual(len(batch.reviewed_routes), 1)
        item = batch.reviewed_routes[0]
        self.assertEqual(item.condition_state, CONDITION_FRESH)
        self.assertEqual(item.condition_factor, 1.0)
        self.assertEqual(item.penalty_reasons, ())
        self.assertAlmostEqual(item.condition_score, scored[0].calibrated_prob, places=6)

    def test_stale_survey_beyond_ttl_is_down_ranked(self) -> None:
        """A survey older than the TTL applies the stale penalty and lowers the score."""
        scored = self._scored(
            [
                {
                    "trail_id": "TRL-STALE",
                    "terrain": "canyon",
                    "distance_km": 16.0,
                    "cumulative_climb_m": 700,
                    "last_surveyed_at": "2026-12-01T08:00:00Z",
                    "storm_after_survey": False,
                }
            ]
        )
        batch = self.service.review_conditions(scored, reference_time=self.reference_time)
        item = batch.reviewed_routes[0]
        self.assertEqual(item.condition_state, CONDITION_STALE)
        self.assertLess(item.condition_factor, 1.0)
        self.assertIn("stale_survey_beyond_ttl", item.penalty_reasons)
        self.assertLess(item.condition_score, scored[0].calibrated_prob)

    def test_storm_after_survey_without_resurvey_penalized_heavier_than_stale(self) -> None:
        """Post-storm un-re-surveyed trails take a stronger penalty than merely stale surveys."""
        routes = [
            {
                "trail_id": "TRL-STORM",
                "terrain": "canyon",
                "distance_km": 18.0,
                "cumulative_climb_m": 800,
                "last_surveyed_at": "2026-12-04T10:00:00Z",
                "storm_after_survey": True,
            },
            {
                "trail_id": "TRL-STALE",
                "terrain": "canyon",
                "distance_km": 18.0,
                "cumulative_climb_m": 800,
                "last_surveyed_at": "2026-12-01T10:00:00Z",
                "storm_after_survey": False,
            },
        ]
        scored = self._scored(routes)
        batch = self.service.review_conditions(scored, reference_time=self.reference_time)
        by_id = {item.scored_route.signal.trail_id: item for item in batch.reviewed_routes}
        self.assertEqual(by_id["TRL-STORM"].condition_state, CONDITION_STORM_UNSURVEYED)
        self.assertEqual(by_id["TRL-STALE"].condition_state, CONDITION_STALE)
        # Same-length routes (no long-route relief): storm factor equals configured storm penalty
        # which is harsher than the stale penalty.
        self.assertLess(
            by_id["TRL-STORM"].condition_factor,
            by_id["TRL-STALE"].condition_factor,
        )

    def test_long_route_relief_softens_but_keeps_penalty(self) -> None:
        """Classic long routes are not buried: they absorb only a share of the base penalty but stay below 1.0."""
        scored = self._scored(
            [
                {
                    "trail_id": "TRL-LONG-STORM",
                    "terrain": "alpine_meadow",
                    "distance_km": 34.0,
                    "cumulative_climb_m": 1850,
                    "last_surveyed_at": "2026-12-04T10:00:00Z",
                    "storm_after_survey": True,
                },
                {
                    "trail_id": "TRL-SHORT-STORM",
                    "terrain": "alpine_meadow",
                    "distance_km": 18.0,
                    "cumulative_climb_m": 800,
                    "last_surveyed_at": "2026-12-04T10:00:00Z",
                    "storm_after_survey": True,
                },
            ]
        )
        batch = self.service.review_conditions(scored, reference_time=self.reference_time)
        by_id = {item.scored_route.signal.trail_id: item for item in batch.reviewed_routes}
        long_item = by_id["TRL-LONG-STORM"]
        short_item = by_id["TRL-SHORT-STORM"]
        self.assertIn("long_route_classic_relief", long_item.penalty_reasons)
        self.assertNotIn("long_route_classic_relief", short_item.penalty_reasons)
        # The long classic line keeps a softer factor than the same-condition short route,
        # so it stays discoverable, but still below 1.0 so risk is not hidden.
        self.assertGreater(long_item.condition_factor, short_item.condition_factor)
        self.assertLess(long_item.condition_factor, 1.0)
        self.assertEqual(short_item.condition_factor, self.service.storm_penalty_factor)

    def test_resurvey_clears_old_penalty_and_recomputes_rank(self) -> None:
        """A fresh re-survey flips the route back to FRESH, invalidating the previous storm penalty."""
        before_routes = [
            {
                "trail_id": "TRL-RESURVEY",
                "terrain": "canyon",
                "distance_km": 20.0,
                "cumulative_climb_m": 900,
                "last_surveyed_at": "2026-12-02T08:00:00Z",
                "storm_after_survey": True,
            }
        ]
        scored_before = self._scored(before_routes)
        before = self.service.review_conditions(scored_before, reference_time=self.reference_time)
        self.assertEqual(before.reviewed_routes[0].condition_state, CONDITION_STORM_UNSURVEYED)
        self.assertLess(before.reviewed_routes[0].condition_factor, 1.0)

        after_routes = [
            {
                "trail_id": "TRL-RESURVEY",
                "terrain": "canyon",
                "distance_km": 20.0,
                "cumulative_climb_m": 900,
                "last_surveyed_at": "2026-12-05T10:30:00Z",
                "storm_after_survey": False,
            }
        ]
        scored_after = self._scored(after_routes)
        after = self.service.review_conditions(scored_after, reference_time=self.reference_time)
        item = after.reviewed_routes[0]
        self.assertEqual(item.condition_state, CONDITION_FRESH)
        self.assertEqual(item.condition_factor, 1.0)
        self.assertEqual(item.penalty_reasons, ())
        self.assertGreater(item.condition_score, before.reviewed_routes[0].condition_score)

    def test_missing_survey_timestamp_treated_as_unreviewed(self) -> None:
        """Routes with no survey record are flagged NEVER_SURVEYED and receive the caution penalty."""
        scored = self._scored(
            [
                {
                    "trail_id": "TRL-NO-SURVEY",
                    "terrain": "forest_trail",
                    "distance_km": 12.0,
                    "cumulative_climb_m": 400,
                }
            ]
        )
        batch = self.service.review_conditions(scored, reference_time=self.reference_time)
        item = batch.reviewed_routes[0]
        self.assertEqual(item.condition_state, CONDITION_NEVER_SURVEYED)
        self.assertLess(item.condition_factor, 1.0)
        self.assertIn("survey_record_missing", item.penalty_reasons)

    def test_malformed_survey_timestamp_does_not_crash(self) -> None:
        """An unparseable survey timestamp degrades to NEVER_SURVEYED instead of raising."""
        scored = self._scored(
            [
                {
                    "trail_id": "TRL-BAD-TS",
                    "terrain": "forest_trail",
                    "distance_km": 12.0,
                    "cumulative_climb_m": 400,
                    "last_surveyed_at": "not-a-timestamp",
                }
            ]
        )
        batch = self.service.review_conditions(scored, reference_time=self.reference_time)
        self.assertEqual(batch.reviewed_routes[0].condition_state, CONDITION_NEVER_SURVEYED)

    def test_down_ranked_route_orders_below_fresh_peer_of_equal_base_score(self) -> None:
        """Condition penalties re-order candidates so penalized trails sink below fresh peers."""
        routes = [
            {
                "trail_id": "TRL-A-FRESH",
                "terrain": "forest_trail",
                "distance_km": 15.0,
                "cumulative_climb_m": 700,
                "completion_rate": 0.86,
                "propensity_score": 0.4,
                "last_surveyed_at": "2026-12-05T06:00:00Z",
                "storm_after_survey": False,
            },
            {
                "trail_id": "TRL-B-STORM",
                "terrain": "forest_trail",
                "distance_km": 15.0,
                "cumulative_climb_m": 700,
                "completion_rate": 0.86,
                "propensity_score": 0.4,
                "last_surveyed_at": "2026-12-04T10:00:00Z",
                "storm_after_survey": True,
            },
        ]
        scored = self._scored(routes)
        batch = self.service.review_conditions(scored, reference_time=self.reference_time)
        ordered_ids = [item.scored_route.signal.trail_id for item in batch.reviewed_routes]
        self.assertEqual(ordered_ids[0], "TRL-A-FRESH")
        self.assertEqual(ordered_ids[1], "TRL-B-STORM")


if __name__ == "__main__":
    unittest.main()
