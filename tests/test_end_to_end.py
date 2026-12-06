"""End-to-end integration tests for WAL propagation, CLI commands, and ThreadingHTTPServer."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path

from maritime_rag_guard.circular_rev_index import CircularClause
from maritime_rag_guard.cli import MaritimeGuardPipeline, main as cli_main
from maritime_rag_guard.core.maritime_wal import MaritimeGuardError
from maritime_rag_guard.server import MaritimeHttpRouter, build_maritime_server


class TestMaritimeEndToEnd(unittest.TestCase):
    """Verify full cross-module WAL propagation, CLI subcommands, and HTTP server."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "e2e.sqlite3"
        self.policy_path = Path(__file__).resolve().parents[1] / "configs" / "maritime_guard_policy.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_wal_propagation_supersession_cuts_old_circular_and_evicts_cache(self) -> None:
        pipeline = MaritimeGuardPipeline(self.db_path, self.policy_path)
        s1 = pipeline.qa_ledger.troubleshoot(
            session_id="e2e-1",
            vessel_class="CONTAINER_PANAMAX",
            endorsements=("ENGINE_CHIEF_CLASS1",),
            turns=("辅机滑油主管压力低于 0.22 MPa",),
            query_ts="2026-12-05T11:00:00Z",
        )
        self.assertEqual(s1.citations[0]["circular_id"], "CIR-CCS-2026-14")
        self.assertEqual(s1.applicable_circular_ids, ("CIR-CCS-2026-14",))

        pipeline.rev_index.register_circular(
            circular_id="CIR-CCS-2028-01",
            society="CCS",
            title="2028 Revised Rule",
            status="ACTIVE",
            superseded_by=None,
            effective_from="2028-01-01T00:00:00Z",
            effective_until="2030-01-01T00:00:00Z",
            allowed_vessel_classes=("CONTAINER_PANAMAX", "BULK_CAPESIZE", "LNG_MEMBRANE"),
            required_endorsement="ENGINE_CHIEF_CLASS1",
            clauses=(CircularClause("CCS-28-01-5.1", "辅机滑油主管压力低于 0.24 MPa 自动起动备用泵"),),
        )
        pipeline.rev_index.supersede_circular("CIR-CCS-2026-14", "CIR-CCS-2028-01", expected_lock_version=1)
        s2 = pipeline.qa_ledger.troubleshoot(
            session_id="e2e-2",
            vessel_class="CONTAINER_PANAMAX",
            endorsements=("ENGINE_CHIEF_CLASS1",),
            turns=("辅机滑油主管压力低于 0.22 MPa",),
            query_ts="2028-02-01T00:00:00Z",
        )
        self.assertFalse(s2.cache_hit)
        self.assertIn("CIR-CCS-2026-14", s2.cut_obsolete_ids)
        self.assertEqual(s2.citations[0]["circular_id"], "CIR-CCS-2028-01")
        self.assertEqual(s2.applicable_circular_ids, ("CIR-CCS-2028-01",))

    def test_cli_demo_and_degraded_emit_structured_json(self) -> None:
        buf_demo = io.StringIO()
        with redirect_stdout(buf_demo):
            rc1 = cli_main(["--db", str(self.db_path), "--policy", str(self.policy_path), "demo"])
        self.assertEqual(rc1, 0)
        demo = json.loads(buf_demo.getvalue())
        self.assertEqual(demo["scenario"], "demo")
        self.assertTrue(demo["repeat_cache_hit"])
        self.assertTrue(demo["post_revision_cache_invalidated"])
        self.assertEqual(demo["replay_comparison"]["drift_status"], "REVISION_CUT_DRIFT")

        buf_deg = io.StringIO()
        with redirect_stdout(buf_deg):
            rc2 = cli_main(["--db", str(self.db_path), "--policy", str(self.policy_path), "degraded"])
        self.assertEqual(rc2, 0)
        deg = json.loads(buf_deg.getvalue())
        self.assertEqual(deg["acl_denied_sheet"]["sheet_status"], "DENIED_ACL_EMPTY")
        self.assertEqual(deg["window_overlap_error"]["code"], "CIRCULAR_WINDOW_OVERLAP")
        self.assertEqual(deg["revision_cycle_error"]["code"], "CIRCULAR_REVISION_CYCLE")
        self.assertEqual(deg["stale_lock_error"]["code"], "STALE_ACL_VERSION_CONFLICT")

    def test_cli_troubleshoot_and_replay_subcommands(self) -> None:
        buf_ts = io.StringIO()
        with redirect_stdout(buf_ts):
            rc1 = cli_main(
                [
                    "--db",
                    str(self.db_path),
                    "troubleshoot",
                    "--vessel-class",
                    "LNG_MEMBRANE",
                    "--endorsements",
                    "IGF_ADV_ENDORSEMENT",
                    "--query",
                    "LNG 高压供气压缩机干气密封氮气吹扫压差",
                ]
            )
        self.assertEqual(rc1, 0)
        sheet = json.loads(buf_ts.getvalue())
        self.assertEqual(sheet["citations"][0]["circular_id"], "CIR-DNV-2026-03")

        buf_rpl = io.StringIO()
        with redirect_stdout(buf_rpl):
            rc2 = cli_main(["--db", str(self.db_path), "replay", "--sheet-id", sheet["sheet_id"]])
        self.assertEqual(rc2, 0)
        comp = json.loads(buf_rpl.getvalue())
        self.assertTrue(comp["citations_match"])

    def test_sample_data_scenarios_execute_cleanly(self) -> None:
        sdir = Path(__file__).resolve().parents[1] / "sample_data"
        dialog = json.loads((sdir / "engineer_dialog_turns.json").read_text(encoding="utf-8"))
        degraded = json.loads((sdir / "degraded_acl_and_revs.json").read_text(encoding="utf-8"))

        pipeline = MaritimeGuardPipeline(self.db_path, self.policy_path)
        sheet = pipeline.qa_ledger.troubleshoot(
            session_id=dialog["session_id"],
            vessel_class=dialog["vessel_class"],
            endorsements=dialog["endorsements"],
            turns=dialog["turns"],
            query_ts=dialog["query_ts"],
        )
        self.assertEqual(sheet.sheet_status, "EVIDENCE_GROUNDED")
        self.assertTrue(sheet.zero_obsolete_verified)

        denied = pipeline.qa_ledger.troubleshoot(
            session_id="deg-sample",
            vessel_class=degraded["restricted_acl_case"]["vessel_class"],
            endorsements=degraded["restricted_acl_case"]["endorsements"],
            turns=degraded["restricted_acl_case"]["turns"],
            query_ts=degraded["restricted_acl_case"]["query_ts"],
        )
        self.assertEqual(denied.sheet_status, "DENIED_ACL_EMPTY")

    def test_http_server_healthz_routes_and_troubleshoot_endpoint(self) -> None:
        router = MaritimeHttpRouter(self.db_path, self.policy_path)
        srv = build_maritime_server("127.0.0.1", 0, router)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["service"], "maritime_rag_guard")

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/routes", timeout=3) as resp:
                routes = json.loads(resp.read().decode("utf-8"))
                self.assertGreaterEqual(len(routes["routes"]), 10)

            applicable_payload = json.dumps(
                {
                    "vessel_class": "CONTAINER_PANAMAX",
                    "query_ts": "2026-12-05T11:00:00Z",
                    "society": "CCS",
                }
            ).encode("utf-8")
            applicable_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/circulars/applicable-versions",
                data=applicable_payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(applicable_req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                applicable = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(applicable["has_applicable_version"])
                self.assertEqual(applicable["applicable_circular_ids"], ["CIR-CCS-2026-14"])

            payload = json.dumps(
                {
                    "session_id": "http-1",
                    "vessel_class": "CONTAINER_PANAMAX",
                    "endorsements": ["ENGINE_CHIEF_CLASS1"],
                    "turns": ["Ｎｏ．２辅机 滑油压力报警 0.20 MPa", "它的备用滑油泵没起动"],
                    "query_ts": "2026-12-05T11:00:00Z",
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/troubleshoot",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                sheet = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(sheet["zero_obsolete_verified"])
                self.assertEqual(sheet["sheet_status"], "EVIDENCE_GROUNDED")
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=2)

    def test_scope_closed_troubleshoot_resolves_applicable_version(self) -> None:
        """Parallel vessel releases coexist, and troubleshooting resolves the right applicable version."""
        pipeline = MaritimeGuardPipeline(self.db_path, self.policy_path)
        # Same-society parallel release for a vessel class outside every existing CCS scope.
        pipeline.rev_index.register_circular(
            circular_id="CIR-CCS-2026-RORO",
            society="CCS",
            title="Parallel RORO Release",
            status="ACTIVE",
            superseded_by=None,
            effective_from="2026-09-01T00:00:00Z",
            effective_until="2027-09-01T00:00:00Z",
            allowed_vessel_classes=("RORO_PCTC",),
            required_endorsement="ENGINE_CHIEF_CLASS1",
            clauses=(CircularClause("RORO-1", "汽车船滚装系固并行规范"),),
        )

        container = pipeline.rev_index.resolve_applicable_versions(
            "CONTAINER_PANAMAX", "2026-12-05T11:00:00Z", society="CCS"
        )
        roro = pipeline.rev_index.resolve_applicable_versions(
            "RORO_PCTC", "2026-12-05T11:00:00Z", society="CCS"
        )
        self.assertEqual(container.applicable_circular_ids, ("CIR-CCS-2026-14",))
        self.assertEqual(roro.applicable_circular_ids, ("CIR-CCS-2026-RORO",))

        # Narrowed successor must be rejected, preserving the sole LNG/BULK basis.
        pipeline.rev_index.register_circular(
            circular_id="CIR-CCS-NARROW",
            society="CCS",
            title="Narrow Successor",
            status="ACTIVE",
            superseded_by=None,
            effective_from="2028-01-01T00:00:00Z",
            effective_until="2030-01-01T00:00:00Z",
            allowed_vessel_classes=("CONTAINER_PANAMAX",),
            required_endorsement="ENGINE_CHIEF_CLASS1",
            clauses=(CircularClause("NARROW-1", "缩窄继任"),),
        )
        with self.assertRaises(MaritimeGuardError) as ctx:
            pipeline.rev_index.supersede_circular("CIR-CCS-2026-14", "CIR-CCS-NARROW", expected_lock_version=1)
        self.assertEqual(ctx.exception.code, "SUPERSEDE_SCOPE_GAP")
        lng = pipeline.rev_index.resolve_applicable_versions(
            "LNG_MEMBRANE", "2026-12-05T11:00:00Z", society="CCS"
        )
        self.assertEqual(lng.applicable_circular_ids, ("CIR-CCS-2026-14",))

    def test_http_server_stale_lock_supersede_returns_409(self) -> None:
        router = MaritimeHttpRouter(self.db_path, self.policy_path)
        srv = build_maritime_server("127.0.0.1", 0, router)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/circulars/CIR-CCS-2026-14/supersede",
                data=json.dumps({"new_circular_id": "CIR-DNV-2026-03", "expected_lock_version": 777}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=3)
            self.assertEqual(ctx.exception.code, 409)
            err = json.loads(ctx.exception.read().decode("utf-8"))
            self.assertEqual(err["error"], "STALE_ACL_VERSION_CONFLICT")
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=2)
