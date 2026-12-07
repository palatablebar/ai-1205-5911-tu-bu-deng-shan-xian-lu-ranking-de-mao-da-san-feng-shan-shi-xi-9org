"""End-to-end integration tests covering full pipeline, CLI commands, and live HTTP server."""

from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

from trail_hiking_rank.cli import TrailRerankPipeline, main as cli_main
from trail_hiking_rank.server import create_http_server
from trail_hiking_rank.trail_effort_ranker import HikerQueryContext


def _http_json(url: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


class TestEndToEnd(unittest.TestCase):
    """End-to-end tests across all 7 modules, CLI entrypoints, and ThreadingHTTPServer."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "e2e_trail.db"

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_full_pipeline_rerank_excludes_closed_trails_and_conserves_quota(self) -> None:
        """Full 7-module pipeline excludes closed TRL-104, conserves quota, and persists audit log."""
        pipeline = TrailRerankPipeline(db_path=self.db_path)
        query = HikerQueryContext(
            query_id="Q-E2E-1",
            query_text="周末中级徒步 峡谷高山草甸林道丹霞海岸线",
            fitness_level="intermediate",
            target_distance_km=16.0,
            target_climb_m=750.0,
            top_k=8,
        )
        result = pipeline.rerank(query=query)
        self.assertEqual(result["status"], "OK")
        self.assertTrue(result["quota_plan"]["conservation_verified"])
        self.assertEqual(result["packed_sequence"]["actual_k"], 8)
        selected_ids = {e["trail_id"] for e in result["packed_sequence"]["entries"]}
        self.assertNotIn("TRL-104", selected_ids)
        self.assertEqual(result["packed_sequence"]["consecutive_terrain_violations"], 0)
        self.assertIsNotNone(pipeline.decision_log.get_decision(result["decision_id"]))

    def test_end_to_end_version_propagation_across_three_modules(self) -> None:
        """Publishing a closure via config DB propagates config_hash across M3, M4, M7."""
        pipeline = TrailRerankPipeline(db_path=self.db_path)
        old_hash = pipeline.config_service.get_active_snapshot().config_hash
        receipt = pipeline.publish_closure(
            expected_revision=1,
            trail_id="TRL-103",
            region="yunnan_shangrila",
            severity="P1_MUDSLIDE_EVACUATION",
            rainfall_mm_24h=96.0,
            reason="e2e storm closure",
        )
        new_hash = receipt.new_hash
        self.assertNotEqual(old_hash, new_hash)
        self.assertEqual(pipeline.quota_service.active_config_hash, new_hash)
        self.assertEqual(pipeline.closure_service.active_config_hash, new_hash)
        self.assertEqual(pipeline.decision_log.active_config_hash, new_hash)

        query = HikerQueryContext(query_id="Q-E2E-PROP", query_text="峡谷高山徒步", top_k=6)
        res = pipeline.rerank(query=query)
        self.assertEqual(res["config_hash"], new_hash)
        selected_ids = {e["trail_id"] for e in res["packed_sequence"]["entries"]}
        self.assertNotIn("TRL-103", selected_ids)

    def test_cli_demo_outputs_valid_json(self) -> None:
        """CLI `demo` command exits 0 and outputs valid structured JSON."""
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            code = cli_main(["demo", "--db-path", str(self.db_path)])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["status"], "OK")
        self.assertTrue(payload["snapshot_exported"])
        self.assertEqual(payload["wal_mode"].lower(), "wal")

    def test_cli_degraded_outputs_valid_json(self) -> None:
        """CLI `degraded` command exits 0 and exercises dirty storm, OOD, empty, and circuit break."""
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            code = cli_main(["degraded", "--db-path", str(self.db_path)])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["mode"], "degraded_drill")
        self.assertTrue(payload["ood_rejection_result"]["ood_rejected"])
        self.assertEqual(payload["empty_pool_result"]["status"], "EMPTY_CANDIDATES")
        self.assertEqual(payload["circuit_breaker_receipt"]["action"], "circuit_break")

    def test_live_http_server_rerank_and_routes_endpoints(self) -> None:
        """Live ThreadingHTTPServer on port 0 serves /healthz, /routes, and /api/v1/trail/rerank."""
        server, _ = create_http_server(host="127.0.0.1", port=0, db_path=self.db_path)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{port}"
            status, health = _http_json(f"{base}/healthz")
            self.assertEqual(status, 200)
            self.assertEqual(health["status"], "healthy")
            self.assertEqual(health["wal_mode"].lower(), "wal")

            status, routes_doc = _http_json(f"{base}/routes")
            self.assertEqual(status, 200)
            self.assertGreaterEqual(routes_doc["count"], 10)

            status, rerank_doc = _http_json(
                f"{base}/api/v1/trail/rerank",
                method="POST",
                payload={
                    "query_id": "Q-HTTP-1",
                    "query_text": "周末中级徒步 峡谷高山草甸林道",
                    "fitness_level": "intermediate",
                    "top_k": 6,
                },
            )
            self.assertEqual(status, 200)
            self.assertEqual(rerank_doc["status"], "OK")
            self.assertEqual(rerank_doc["packed_sequence"]["actual_k"], 6)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_live_http_server_optimistic_publish_conflict_rollback_and_recent_decisions(self) -> None:
        """Live HTTP server enforces 409 optimistic lock conflict, rollback, and recent decision query."""
        server, _ = create_http_server(host="127.0.0.1", port=0, db_path=self.db_path)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{port}"
            status, pub_ok = _http_json(
                f"{base}/api/v1/trail/closure/publish",
                method="POST",
                payload={
                    "expected_revision": 1,
                    "trail_id": "TRL-107",
                    "region": "gansu_zhangye",
                    "severity": "P2_OFFICIAL_CLOSURE",
                },
            )
            self.assertEqual(status, 200)
            self.assertEqual(pub_ok["new_revision"], 2)

            status, conflict = _http_json(
                f"{base}/api/v1/trail/closure/publish",
                method="POST",
                payload={"expected_revision": 1, "trail_id": "TRL-108"},
            )
            self.assertEqual(status, 409)
            self.assertEqual(conflict["error"], "revision_conflict")

            status, rb_ok = _http_json(
                f"{base}/api/v1/trail/closure/rollback",
                method="POST",
                payload={"target_revision": 1, "expected_revision": 2},
            )
            self.assertEqual(status, 200)
            self.assertEqual(rb_ok["new_revision"], 3)

            _, _ = _http_json(
                f"{base}/api/v1/trail/rerank",
                method="POST",
                payload={"query_id": "Q-HTTP-REC", "query_text": "丹霞海岸线周末徒步", "top_k": 5},
            )
            status, recent = _http_json(f"{base}/api/v1/trail/decisions/recent?limit=5")
            self.assertEqual(status, 200)
            self.assertGreaterEqual(recent["count"], 1)
            self.assertEqual(recent["decisions"][0]["config_hash"], rb_ok["new_hash"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


    def test_named_route_admitted_but_pure_hotpot_query_rejected(self) -> None:
        """End-to-end OOD gate: 雨崩神瀑 search is admitted while 雪山火锅 is rejected."""
        pipeline = TrailRerankPipeline(db_path=self.db_path)
        named = pipeline.rerank(
            HikerQueryContext(query_id="Q-E2E-NAMED", query_text="雨崩神瀑徒步怎么走", top_k=8)
        )
        self.assertEqual(named["status"], "OK")
        self.assertFalse(named["ood_rejected"])
        self.assertIn("TRL-117", {e["trail_id"] for e in named["packed_sequence"]["entries"]})

        hotpot = pipeline.rerank(
            HikerQueryContext(query_id="Q-E2E-HOTPOT", query_text="雪山火锅", top_k=5)
        )
        self.assertEqual(hotpot["status"], "OOD_REJECTED")
        self.assertTrue(hotpot["ood_rejected"])
        self.assertIn("non_outdoor_intent_detected", hotpot["rejection_reason"])

    def test_condition_review_penalizes_storm_unsurveyed_and_clears_after_resurvey(self) -> None:
        """Post-storm un-re-surveyed long route is down-ranked, then recovers after a fresh survey."""
        pipeline = TrailRerankPipeline(db_path=self.db_path)
        routes = pipeline.load_default_routes()
        query = HikerQueryContext(
            query_id="Q-E2E-COND",
            query_text="高海拔重装拉练 雪山草甸垭口穿越",
            fitness_level="advanced",
            top_k=12,
        )
        before = pipeline.rerank(query=query, raw_routes=routes)
        before_map = {x["trail_id"]: x for x in before["condition_review"]["reviewed_routes"]}
        self.assertEqual(before_map["TRL-118"]["condition_state"], "STORM_AFTER_SURVEY")
        self.assertLess(before_map["TRL-118"]["condition_factor"], 1.0)
        self.assertIn("long_route_classic_relief", before_map["TRL-118"]["penalty_reasons"])

        resurveyed = [dict(r) for r in routes]
        for route in resurveyed:
            if route["trail_id"] == "TRL-118":
                route["storm_after_survey"] = False
                route["last_surveyed_at"] = "2026-12-05T10:30:00Z"
        after = pipeline.rerank(query=query, raw_routes=resurveyed)
        after_map = {x["trail_id"]: x for x in after["condition_review"]["reviewed_routes"]}
        self.assertEqual(after_map["TRL-118"]["condition_state"], "FRESH")
        self.assertEqual(after_map["TRL-118"]["condition_factor"], 1.0)

    def test_evening_departure_removes_routes_that_cannot_finish_before_sunset(self) -> None:
        """Evening daylight window moves too-long routes off the board and keeps feasible ones."""
        pipeline = TrailRerankPipeline(db_path=self.db_path)
        query = HikerQueryContext(
            query_id="Q-E2E-DAY",
            query_text="傍晚短途徒步 海岸线林道",
            fitness_level="intermediate",
            top_k=6,
            reference_time="2026-12-05T15:30:00Z",
            departure_time="2026-12-05T15:30:00Z",
            sunset_time="2026-12-05T19:30:00Z",
        )
        result = pipeline.rerank(query=query)
        daylight = result["daylight_window"]
        self.assertTrue(daylight["active"])
        self.assertGreater(daylight["eliminated_count"], 0)
        # Every final-board entry must come from the daylight-feasible survivor set.
        feasible = {s["trail_id"] for s in daylight["survivors"]}
        self.assertTrue(all(e["trail_id"] in feasible for e in result["packed_sequence"]["entries"]))
        for removed in daylight["eliminated"]:
            self.assertGreater(removed["estimated_hours"], removed["available_daylight_hours"])

    def test_daylight_filter_inactive_without_sunset_window(self) -> None:
        """Without departure/sunset inputs the daylight filter stays inactive and removes nothing."""
        pipeline = TrailRerankPipeline(db_path=self.db_path)
        result = pipeline.rerank(
            HikerQueryContext(query_id="Q-E2E-NODAY", query_text="周末中级徒步 峡谷", top_k=6)
        )
        self.assertFalse(result["daylight_window"]["active"])
        self.assertEqual(result["daylight_window"]["eliminated_count"], 0)


if __name__ == "__main__":
    unittest.main()
