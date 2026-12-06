"""Service facade coordinating RAG pipeline, cache invalidation, WAL ledger, and replay."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Sequence

from maritime_rag_guard.circular_rev_index.service import CircularRevIndexService
from maritime_rag_guard.core.maritime_wal import (
    MaritimeGuardError,
    MaritimeGuardPolicy,
    MaritimeWalVault,
    canonical_digest,
)
from maritime_rag_guard.engine_dialog_norm.service import EngineDialogNormService
from maritime_rag_guard.hull_hybrid_search.service import HullHybridSearchService
from maritime_rag_guard.maritime_qa_ledger.contracts import (
    SheetReplayComparison,
    TroubleshootingBasisSheet,
)
from maritime_rag_guard.maritime_qa_ledger.evidence_auditor import (
    assemble_basis_sheet,
    build_cache_key,
    build_guard_digest,
    compare_sheet_replay,
)
from maritime_rag_guard.obsolete_notice_cut.service import ObsoleteNoticeCutService
from maritime_rag_guard.quote_span_builder.service import QuoteSpanBuilderService
from maritime_rag_guard.vessel_acl_filter.service import VesselAclFilterService


class MaritimeQaLedgerService:
    """Orchestrates pre-retrieval ACL pruning, obsolete cut, RRF search, quotes, and WAL ledger."""

    def __init__(
        self,
        vault: MaritimeWalVault,
        policy: MaritimeGuardPolicy,
        dialog_norm: EngineDialogNormService,
        rev_index: CircularRevIndexService,
        acl_filter: VesselAclFilterService,
        obsolete_cut: ObsoleteNoticeCutService,
        hybrid_search: HullHybridSearchService,
        quote_builder: QuoteSpanBuilderService,
    ) -> None:
        self.vault = vault
        self.policy = policy
        self.dialog_norm = dialog_norm
        self.rev_index = rev_index
        self.acl_filter = acl_filter
        self.obsolete_cut = obsolete_cut
        self.hybrid_search = hybrid_search
        self.quote_builder = quote_builder

    def troubleshoot(
        self,
        session_id: str,
        vessel_class: str,
        endorsements: Sequence[str],
        turns: Sequence[str],
        query_ts: str = "2026-12-05T11:00:00Z",
        allowed_societies: Sequence[str] = (),
        record_ledger: bool = True,
    ) -> TroubleshootingBasisSheet:
        """Execute full guarded RAG pipeline and optionally persist basis sheet to WAL ledger."""
        chain = self.rev_index.chain_summary()
        guard_digest = build_guard_digest(
            engine_revision=self.policy.engine_revision,
            acl_epoch=chain.acl_epoch,
            rev_chain_digest=chain.rev_chain_digest,
            policy_digest=self.policy.digest(),
        )
        evicted = self.vault.evict_stale_cache(guard_digest)
        cache_key = build_cache_key(guard_digest, vessel_class, endorsements, query_ts, turns)
        cached = self.vault.get_cached_sheet(cache_key)
        sheet_id = f"mqa-{uuid.uuid4().hex[:12]}"
        applicable_resolution = self.rev_index.resolve_applicable_versions(
            vessel_class=vessel_class,
            query_ts=query_ts,
            society=allowed_societies[0] if len(allowed_societies) == 1 else None,
        )
        applicable_ids = applicable_resolution.applicable_circular_ids

        if cached is not None:
            payload = json.loads(str(cached["sheet_json"]))
            sheet = TroubleshootingBasisSheet(
                sheet_id=sheet_id,
                session_id=str(payload["session_id"]),
                vessel_class=str(payload["vessel_class"]),
                endorsements=tuple(payload["endorsements"]),
                query_ts=str(payload["query_ts"]),
                acl_epoch=int(payload["acl_epoch"]),
                guard_digest=guard_digest,
                cache_hit=True,
                evicted_stale_cache=evicted,
                expanded_query_terms=tuple(payload["expanded_query_terms"]),
                anaphora_resolutions=tuple(payload["anaphora_resolutions"]),
                pruned_circular_ids=tuple(payload["pruned_circular_ids"]),
                cut_obsolete_ids=tuple(payload["cut_obsolete_ids"]),
                citations=tuple(payload["citations"]),
                zero_obsolete_verified=bool(payload["zero_obsolete_verified"]),
                sheet_status=str(payload["sheet_status"]),
                diagnostics=tuple(payload.get("diagnostics", [])),
                applicable_circular_ids=tuple(
                    payload.get("applicable_circular_ids", applicable_ids)
                ),
            )
        else:
            dialog = self.dialog_norm.normalize_turns(session_id=session_id, turns=turns)
            circulars = self.rev_index.list_circulars()
            acl_res = self.acl_filter.filter_candidates(
                circulars=circulars,
                vessel_class=vessel_class,
                endorsements=endorsements,
                allowed_societies=allowed_societies,
                acl_epoch=chain.acl_epoch,
            )
            cut_res = self.obsolete_cut.cut_candidates(acl_res.permitted_clauses, query_ts=query_ts)
            search_res = self.hybrid_search.search(dialog.query_terms, cut_res.eligible_clauses)
            quote_res = self.quote_builder.build_quotes(
                hits=search_res.hits,
                obsolete_circular_ids=chain.obsolete_ids,
                raise_on_obsolete_leak=True,
            )
            sheet = assemble_basis_sheet(
                sheet_id=sheet_id,
                dialog=dialog,
                acl_res=acl_res,
                cut_res=cut_res,
                search_res=search_res,
                quote_res=quote_res,
                guard_digest=guard_digest,
                query_ts=query_ts,
                cache_hit=False,
                evicted_stale_cache=evicted,
                applicable_circular_ids=applicable_ids,
            )
            now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            self.vault.put_cached_sheet(
                cache_key=cache_key,
                guard_digest=guard_digest,
                sheet_json=json.dumps(sheet.to_dict(), ensure_ascii=False, sort_keys=True),
                created_at=now_iso,
            )

        if record_ledger:
            self._persist_sheet(sheet, turns, allowed_societies)
        return sheet

    def replay_sheet(self, sheet_id: str) -> SheetReplayComparison:
        """Replay a recorded WAL basis sheet under current circular revisions and ACL epoch."""
        row = self.vault.get_ledger_sheet(sheet_id)
        if row is None:
            raise MaritimeGuardError("SHEET_NOT_FOUND", f"Unknown sheet_id: {sheet_id}", {"sheet_id": sheet_id})
        stored = json.loads(str(row["sheet_json"]))
        replayed = self.troubleshoot(
            session_id=str(stored["session_id"]),
            vessel_class=str(stored["vessel_class"]),
            endorsements=stored["endorsements"],
            turns=stored["raw_turns"],
            query_ts=str(stored["query_ts"]),
            allowed_societies=stored.get("allowed_societies", []),
            record_ledger=False,
        )
        return compare_sheet_replay(row, replayed)

    def recent_sheets(self, limit: int = 20) -> list[dict[str, Any]]:
        """List recent QA basis sheets stored in WAL."""
        rows = self.vault.list_ledger_sheets(limit=limit)
        out: list[dict[str, Any]] = []
        for r in rows:
            parsed = json.loads(str(r["sheet_json"]))
            out.append(
                {
                    "sheet_id": r["sheet_id"],
                    "session_id": r["session_id"],
                    "vessel_class": r["vessel_class"],
                    "acl_epoch": r["acl_epoch"],
                    "sheet_status": parsed.get("sheet_status"),
                    "citation_count": len(parsed.get("citations", [])),
                    "recorded_at": r["recorded_at"],
                }
            )
        return out

    def _persist_sheet(
        self,
        sheet: TroubleshootingBasisSheet,
        turns: Sequence[str],
        allowed_societies: Sequence[str],
    ) -> None:
        envelope = sheet.to_dict()
        envelope["raw_turns"] = list(turns)
        envelope["allowed_societies"] = list(allowed_societies)
        now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        self.vault.insert_ledger_sheet(
            {
                "sheet_id": sheet.sheet_id,
                "session_id": sheet.session_id,
                "vessel_class": sheet.vessel_class,
                "acl_epoch": sheet.acl_epoch,
                "guard_digest": sheet.guard_digest,
                "sheet_json": json.dumps(envelope, ensure_ascii=False, sort_keys=True),
                "citations_digest": canonical_digest(list(sheet.citations)),
                "recorded_at": now_iso,
            }
        )
