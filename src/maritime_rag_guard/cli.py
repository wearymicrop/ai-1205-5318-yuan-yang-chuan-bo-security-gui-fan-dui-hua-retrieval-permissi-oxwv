"""Command-line interface for maritime_rag_guard conversational RAG and revision audits."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from maritime_rag_guard.circular_rev_index.contracts import CircularClause
from maritime_rag_guard.circular_rev_index.service import CircularRevIndexService
from maritime_rag_guard.core.maritime_wal import (
    MaritimeGuardError,
    MaritimeGuardPolicy,
    MaritimeWalVault,
    load_maritime_policy,
)
from maritime_rag_guard.engine_dialog_norm.service import EngineDialogNormService
from maritime_rag_guard.hull_hybrid_search.service import HullHybridSearchService
from maritime_rag_guard.maritime_qa_ledger.service import MaritimeQaLedgerService
from maritime_rag_guard.obsolete_notice_cut.service import ObsoleteNoticeCutService
from maritime_rag_guard.quote_span_builder.service import QuoteSpanBuilderService
from maritime_rag_guard.vessel_acl_filter.service import VesselAclFilterService


class MaritimeGuardPipeline:
    """Wired seven-subpackage runtime for guarded maritime conversational troubleshooting."""

    def __init__(self, db_path: str | Path, policy_path: str | Path | None = None) -> None:
        self.policy: MaritimeGuardPolicy = load_maritime_policy(policy_path)
        self.vault = MaritimeWalVault(db_path)
        self.dialog_norm = EngineDialogNormService()
        self.rev_index = CircularRevIndexService(self.vault, namespace=self.policy.society_namespace)
        self.rev_index.ensure_seed_corpus()
        self.acl_filter = VesselAclFilterService()
        self.obsolete_cut = ObsoleteNoticeCutService(self.rev_index)
        self.hybrid_search = HullHybridSearchService(self.policy)
        self.quote_builder = QuoteSpanBuilderService()
        self.qa_ledger = MaritimeQaLedgerService(
            vault=self.vault,
            policy=self.policy,
            dialog_norm=self.dialog_norm,
            rev_index=self.rev_index,
            acl_filter=self.acl_filter,
            obsolete_cut=self.obsolete_cut,
            hybrid_search=self.hybrid_search,
            quote_builder=self.quote_builder,
        )


def run_demo_scenario(pipeline: MaritimeGuardPipeline) -> dict[str, Any]:
    """Execute multi-turn troubleshooting, circular supersession, cache eviction, and replay."""
    turns = (
        "船上 Ｎｏ．２辅机 滑油压力报警 0.20 MPa，滤器压差偏高。",
        "如果它的备用滑油泵没自启，而且滤筒压差超过 0.08 MPa，按现行规范该怎么处置？",
    )
    sheet1 = pipeline.qa_ledger.troubleshoot(
        session_id="demo-session-1",
        vessel_class="CONTAINER_PANAMAX",
        endorsements=("ENGINE_CHIEF_CLASS1",),
        turns=turns,
        query_ts="2026-12-05T11:00:00Z",
    )
    sheet1_cached = pipeline.qa_ledger.troubleshoot(
        session_id="demo-session-1",
        vessel_class="CONTAINER_PANAMAX",
        endorsements=("ENGINE_CHIEF_CLASS1",),
        turns=turns,
        query_ts="2026-12-05T11:00:00Z",
    )

    # Register newer revision and supersede CIR-CCS-2026-14 to observe cache eviction & replay drift.
    # The successor must cover every vessel class served by the old circular (scope-closure guard).
    pipeline.rev_index.register_circular(
        circular_id="CIR-CCS-2028-01",
        society="CCS",
        title="Auxiliary Engine Lube Oil Pressure Updated 2028 Circular",
        status="ACTIVE",
        superseded_by=None,
        effective_from="2028-01-01T00:00:00Z",
        effective_until="2030-01-01T00:00:00Z",
        allowed_vessel_classes=("CONTAINER_PANAMAX", "BULK_CAPESIZE", "LNG_MEMBRANE"),
        required_endorsement="ENGINE_CHIEF_CLASS1",
        clauses=(
            CircularClause(
                clause_id="CCS-28-01-5.1",
                text="辅机滑油主管压力低于 0.24 MPa 时必须自动连锁起动电动备用滑油泵并检查滤筒压差。",
                position_rank=1,
            ),
        ),
    )
    supersede_res = pipeline.rev_index.supersede_circular(
        old_circular_id="CIR-CCS-2026-14",
        new_circular_id="CIR-CCS-2028-01",
        expected_lock_version=1,
    )
    sheet2 = pipeline.qa_ledger.troubleshoot(
        session_id="demo-session-2",
        vessel_class="CONTAINER_PANAMAX",
        endorsements=("ENGINE_CHIEF_CLASS1",),
        turns=turns,
        query_ts="2028-02-01T00:00:00Z",
    )
    replay = pipeline.qa_ledger.replay_sheet(sheet1.sheet_id)

    return {
        "scenario": "demo",
        "initial_sheet": sheet1.to_dict(),
        "repeat_cache_hit": sheet1_cached.cache_hit,
        "supersede_acl_epoch": supersede_res["acl_epoch"],
        "post_revision_cache_invalidated": not sheet2.cache_hit,
        "post_revision_sheet": sheet2.to_dict(),
        "replay_comparison": replay.to_dict(),
    }


def run_degraded_scenario(pipeline: MaritimeGuardPipeline) -> dict[str, Any]:
    """Exercise degraded edge cases: ACL denial, window overlap, revision cycle, stale lock."""
    acl_denied = pipeline.qa_ledger.troubleshoot(
        session_id="deg-acl-1",
        vessel_class="BULK_CAPESIZE",
        endorsements=("ENGINE_WATCH_CLASS2",),
        turns=("LNG 压缩机干气密封氮气吹扫压差报警怎么处理？",),
        query_ts="2026-12-05T11:00:00Z",
    )

    overlap_err: dict[str, Any] = {}
    try:
        pipeline.rev_index.register_circular(
            circular_id="CIR-CCS-OVERLAP",
            society="CCS",
            title="Overlapping Circular Test",
            status="ACTIVE",
            superseded_by=None,
            effective_from="2026-09-01T00:00:00Z",
            effective_until="2029-06-01T00:00:00Z",
            allowed_vessel_classes=("CONTAINER_PANAMAX",),
            required_endorsement="ENGINE_CHIEF_CLASS1",
            clauses=(CircularClause("OV-1", "测试交叠通函"),),
        )
    except MaritimeGuardError as exc:
        overlap_err = {"code": exc.code, "message": exc.message}

    cycle_err: dict[str, Any] = {}
    try:
        current_lock = pipeline.rev_index.get_circular("CIR-CCS-2026-14").lock_version
        pipeline.rev_index.supersede_circular(
            old_circular_id="CIR-CCS-2026-14",
            new_circular_id="CIR-CCS-2024-08",
            expected_lock_version=current_lock,
        )
    except MaritimeGuardError as exc:
        cycle_err = {"code": exc.code, "message": exc.message}

    stale_err: dict[str, Any] = {}
    try:
        pipeline.rev_index.bump_acl_epoch(expected_lock_version=999)
    except MaritimeGuardError as exc:
        stale_err = {"code": exc.code, "message": exc.message}

    return {
        "scenario": "degraded",
        "acl_denied_sheet": acl_denied.to_dict(),
        "window_overlap_error": overlap_err,
        "revision_cycle_error": cycle_err,
        "stale_lock_error": stale_err,
    }


def build_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser with demo, degraded, troubleshoot, and replay subcommands."""
    parser = argparse.ArgumentParser(prog="maritime-rag-guard", description="Maritime RAG ACL and revision guard CLI")
    parser.add_argument("--db", default=os.environ.get("MARITIME_RAG_DB", ""), help="SQLite WAL path")
    parser.add_argument("--policy", default=os.environ.get("MARITIME_GUARD_POLICY", ""), help="Policy JSON path")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run standard multi-turn RAG + circular supersession + replay demo")
    sub.add_parser("degraded", help="Run degraded ACL denial, overlap, cycle, and stale-lock demo")

    ts = sub.add_parser("troubleshoot", help="Run guarded conversational troubleshooting query")
    ts.add_argument("--session-id", default="cli-session")
    ts.add_argument("--vessel-class", required=True)
    ts.add_argument("--endorsements", default="ENGINE_CHIEF_CLASS1")
    ts.add_argument("--query", action="append", required=True)
    ts.add_argument("--query-ts", default="2026-12-05T11:00:00Z")

    rp = sub.add_parser("replay", help="Replay a recorded WAL basis sheet")
    rp.add_argument("--sheet-id", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint writing structured JSON to stdout."""
    parser = build_parser()
    args = parser.parse_args(argv)
    policy_path = args.policy or None
    if args.db:
        pipeline = MaritimeGuardPipeline(args.db, policy_path=policy_path)
        return _execute_cli(args, pipeline)
    with tempfile.TemporaryDirectory() as tmp:
        pipeline = MaritimeGuardPipeline(Path(tmp) / "maritime_cli.sqlite3", policy_path=policy_path)
        return _execute_cli(args, pipeline)


def _execute_cli(args: argparse.Namespace, pipeline: MaritimeGuardPipeline) -> int:
    if args.command == "demo":
        out = run_demo_scenario(pipeline)
    elif args.command == "degraded":
        out = run_degraded_scenario(pipeline)
    elif args.command == "troubleshoot":
        ends = [e.strip() for e in str(args.endorsements).split(",") if e.strip()]
        out = pipeline.qa_ledger.troubleshoot(
            session_id=args.session_id,
            vessel_class=args.vessel_class,
            endorsements=ends,
            turns=args.query,
            query_ts=args.query_ts,
        ).to_dict()
    elif args.command == "replay":
        out = pipeline.qa_ledger.replay_sheet(args.sheet_id).to_dict()
    else:
        raise SystemExit(2)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
