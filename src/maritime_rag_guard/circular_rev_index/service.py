"""Service facade for circular revision chains, half-open UTC windows, and ACL epoch locks."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from maritime_rag_guard.circular_rev_index.contracts import (
    AclEpochState,
    ApplicableVersion,
    ApplicableVersionResolution,
    CircularClause,
    CircularRecord,
    RevisionChainSummary,
)
from maritime_rag_guard.circular_rev_index.revision_chain import (
    compute_circular_digest,
    detect_circular_window_overlap,
    detect_supersede_cycle,
    hydrate_circular_record,
    resolve_applicable_circulars,
    resolve_terminal_replacement,
    vessel_scope_gap,
)
from maritime_rag_guard.core.maritime_wal import (
    MaritimeGuardError,
    MaritimeWalVault,
    canonical_digest,
)

SEED_CIRCULARS: tuple[dict[str, Any], ...] = (
    {
        "circular_id": "CIR-CCS-2024-08",
        "society": "CCS",
        "title": "Auxiliary Diesel Lube Oil Pressure Alarm Setpoints (Superseded)",
        "status": "SUPERSEDED",
        "superseded_by": "CIR-CCS-2026-14",
        "effective_from": "2024-01-01T00:00:00Z",
        "effective_until": "2026-07-01T00:00:00Z",
        "allowed_vessel_classes": ["CONTAINER_PANAMAX", "BULK_CAPESIZE", "LNG_MEMBRANE"],
        "required_endorsement": "ENGINE_CHIEF_CLASS1",
        "clauses": [
            {
                "clause_id": "CCS-24-08-3.1",
                "text": "辅机滑油低压报警阈值按 0.18 MPa 整定，无需联动备用泵自启。",
                "position_rank": 1,
            }
        ],
    },
    {
        "circular_id": "CIR-CCS-2026-14",
        "society": "CCS",
        "title": "Auxiliary Engine Lube Oil Pressure & Standby Pump Interlock",
        "status": "ACTIVE",
        "superseded_by": None,
        "effective_from": "2026-07-01T00:00:00Z",
        "effective_until": "2028-01-01T00:00:00Z",
        "allowed_vessel_classes": ["CONTAINER_PANAMAX", "BULK_CAPESIZE", "LNG_MEMBRANE"],
        "required_endorsement": "ENGINE_CHIEF_CLASS1",
        "clauses": [
            {
                "clause_id": "CCS-26-14-4.2",
                "text": "Ｎｏ．２辅机滑油主管压力低于 0.22 MPa 时应触发一级报警并自动起动电动备用滑油泵。",
                "position_rank": 1,
            },
            {
                "clause_id": "CCS-26-14-4.5",
                "text": "若双联滑油滤器压差高于 0.08 MPa，应切换至备用滤筒并检查旁通阀密封。",
                "position_rank": 2,
            },
        ],
    },
    {
        "circular_id": "CIR-DNV-2026-03",
        "society": "DNV",
        "title": "LNG Cryogenic Fuel Gas Supply Compressor Seal Purge",
        "status": "ACTIVE",
        "superseded_by": None,
        "effective_from": "2026-03-01T00:00:00Z",
        "effective_until": "2028-03-01T00:00:00Z",
        "allowed_vessel_classes": ["LNG_MEMBRANE"],
        "required_endorsement": "IGF_ADV_ENDORSEMENT",
        "clauses": [
            {
                "clause_id": "DNV-26-03-7.1",
                "text": "LNG 高压供气压缩机干气密封氮气吹扫压差低于 0.15 MPa 时立即切断 ESD 阀。",
                "position_rank": 1,
            }
        ],
    },
)


class CircularRevIndexService:
    """Maintains classification circulars, half-open UTC intervals, revision DAG, and ACL epochs."""

    def __init__(self, vault: MaritimeWalVault, namespace: str = "CCS_DNV_SOLAS") -> None:
        self.vault = vault
        self.namespace = namespace
        self.vault.ensure_acl_epoch(self.namespace)

    def ensure_seed_corpus(self) -> list[CircularRecord]:
        """Populate default maritime classification circulars if vault is empty."""
        existing = self.list_circulars()
        if existing:
            return existing
        for item in SEED_CIRCULARS:
            self.register_circular(
                circular_id=str(item["circular_id"]),
                society=str(item["society"]),
                title=str(item["title"]),
                status=str(item["status"]),
                superseded_by=item["superseded_by"],
                effective_from=str(item["effective_from"]),
                effective_until=str(item["effective_until"]),
                allowed_vessel_classes=list(item["allowed_vessel_classes"]),
                required_endorsement=str(item["required_endorsement"]),
                clauses=[CircularClause(**c) for c in item["clauses"]],
            )
        return self.list_circulars()

    def list_circulars(self) -> list[CircularRecord]:
        """Return all persisted classification circulars."""
        return [hydrate_circular_record(r) for r in self.vault.list_circulars()]

    def get_acl_epoch(self) -> AclEpochState:
        """Return current ACL epoch state for namespace."""
        row = self.vault.get_acl_epoch(self.namespace)
        return AclEpochState(
            namespace=str(row["namespace"]),
            acl_epoch=int(row["acl_epoch"]),
            lock_version=int(row["lock_version"]),
            updated_at=str(row["updated_at"]),
        )

    def register_circular(
        self,
        circular_id: str,
        society: str,
        title: str,
        status: str,
        superseded_by: str | None,
        effective_from: str,
        effective_until: str,
        allowed_vessel_classes: Sequence[str],
        required_endorsement: str,
        clauses: Sequence[CircularClause | Mapping[str, Any]],
        allow_overlap: bool = False,
    ) -> CircularRecord:
        """Register a circular after validating half-open UTC window and revision DAG."""
        existing = self.list_circulars()
        overlaps = detect_circular_window_overlap(
            circular_id,
            society,
            effective_from,
            effective_until,
            existing,
            candidate_vessel_classes=allowed_vessel_classes,
        )
        if overlaps and not allow_overlap:
            raise MaritimeGuardError(
                "CIRCULAR_WINDOW_OVERLAP",
                f"Circular {circular_id} [{effective_from}, {effective_until}) overlaps {overlaps[0].conflicting_circular_id}",
                {"overlaps": [o.to_dict() for o in overlaps]},
            )
        link_map = {c.circular_id: c.superseded_by for c in existing}
        cycle = detect_supersede_cycle(circular_id, superseded_by, link_map)
        if cycle is not None:
            raise MaritimeGuardError(
                "CIRCULAR_REVISION_CYCLE",
                f"Revision chain cycle detected: {' -> '.join(cycle)}",
                {"cycle": cycle},
            )
        norm_clauses = tuple(
            c if isinstance(c, CircularClause) else CircularClause(str(c["clause_id"]), str(c["text"]), int(c.get("position_rank", 1)))
            for c in clauses
        )
        digest = compute_circular_digest(
            circular_id=circular_id,
            society=society,
            status=status,
            superseded_by=superseded_by,
            effective_from=effective_from,
            effective_until=effective_until,
            allowed_vessel_classes=allowed_vessel_classes,
            required_endorsement=required_endorsement,
            clauses=norm_clauses,
        )
        now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        row_data = {
            "circular_id": circular_id,
            "society": society,
            "title": title,
            "status": status,
            "lock_version": 1,
            "superseded_by": superseded_by,
            "effective_from": effective_from,
            "effective_until": effective_until,
            "allowed_classes_json": json.dumps(list(allowed_vessel_classes), ensure_ascii=False),
            "required_endorsement": required_endorsement,
            "clauses_json": json.dumps([c.to_dict() for c in norm_clauses], ensure_ascii=False),
            "rev_digest": digest,
            "updated_at": now_iso,
        }
        self.vault.upsert_circular(row_data)
        return hydrate_circular_record(row_data)

    def supersede_circular(
        self,
        old_circular_id: str,
        new_circular_id: str,
        expected_lock_version: int,
    ) -> dict[str, Any]:
        """Atomically mark old_circular_id SUPERSEDED by new_circular_id under CAS lock.

        All invariants are validated BEFORE any WAL write, so a rejected replacement
        leaves the old circular fully intact (no dangling links, no lost sole basis):

        1. the old circular exists and the optimistic lock version matches (409 first);
        2. the successor exists and belongs to the same society;
        3. the revision link would not close a DAG cycle;
        4. the successor's vessel-class scope covers every class the old version served,
           so a narrowed successor can never strip a vessel class of its sole basis.
        """
        existing = self.list_circulars()
        by_id = {c.circular_id: c for c in existing}

        old_record = by_id.get(old_circular_id)
        if old_record is None:
            raise MaritimeGuardError(
                "CIRCULAR_NOT_FOUND",
                f"Unknown circular: {old_circular_id}",
                {"circular_id": old_circular_id},
            )
        # Optimistic-lock conflicts are surfaced before any other replacement validation
        # so concurrent writers always receive the 409 conflict semantics they expect.
        if old_record.lock_version != expected_lock_version:
            raise MaritimeGuardError(
                "STALE_ACL_VERSION_CONFLICT",
                f"Lock version mismatch for {old_circular_id}: expected {expected_lock_version}, "
                f"actual {old_record.lock_version}",
                {
                    "circular_id": old_circular_id,
                    "expected_lock_version": expected_lock_version,
                    "actual_lock_version": old_record.lock_version,
                },
            )
        new_record = by_id.get(new_circular_id)
        if new_record is None:
            raise MaritimeGuardError(
                "SUCCESSOR_CIRCULAR_NOT_FOUND",
                f"Supersession target circular does not exist: {new_circular_id}",
                {"old_circular_id": old_circular_id, "new_circular_id": new_circular_id},
            )
        if old_record.society != new_record.society:
            raise MaritimeGuardError(
                "SUPERSEDE_SOCIETY_MISMATCH",
                f"Cannot supersede {old_circular_id} ({old_record.society}) with a "
                f"{new_record.society} circular {new_circular_id}",
                {
                    "old_circular_id": old_circular_id,
                    "new_circular_id": new_circular_id,
                    "old_society": old_record.society,
                    "new_society": new_record.society,
                },
            )

        link_map = {c.circular_id: c.superseded_by for c in existing}
        cycle = detect_supersede_cycle(old_circular_id, new_circular_id, link_map)
        if cycle is not None:
            raise MaritimeGuardError(
                "CIRCULAR_REVISION_CYCLE",
                f"Superseding {old_circular_id} with {new_circular_id} creates cycle: {' -> '.join(cycle)}",
                {"cycle": cycle},
            )

        uncovered = vessel_scope_gap(new_record.allowed_vessel_classes, old_record.allowed_vessel_classes)
        if uncovered:
            raise MaritimeGuardError(
                "SUPERSEDE_SCOPE_GAP",
                f"Successor {new_circular_id} drops vessel classes covered by {old_circular_id}: "
                f"{', '.join(uncovered)}",
                {
                    "old_circular_id": old_circular_id,
                    "new_circular_id": new_circular_id,
                    "uncovered_vessel_classes": list(uncovered),
                    "old_scope": list(old_record.allowed_vessel_classes),
                    "new_scope": list(new_record.allowed_vessel_classes),
                },
            )

        now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        return self.vault.supersede_circular_cas(
            old_circular_id=old_circular_id,
            new_circular_id=new_circular_id,
            expected_lock_version=expected_lock_version,
            namespace=self.namespace,
            changed_at=now_iso,
        )

    def bump_acl_epoch(self, expected_lock_version: int) -> AclEpochState:
        """Advance ACL epoch using optimistic CAS lock check."""
        now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        updated = self.vault.bump_acl_epoch_cas(self.namespace, expected_lock_version, now_iso)
        return AclEpochState(
            namespace=str(updated["namespace"]),
            acl_epoch=int(updated["acl_epoch"]),
            lock_version=int(updated["lock_version"]),
            updated_at=str(updated["updated_at"]),
        )

    def chain_summary(self) -> RevisionChainSummary:
        """Build aggregate revision chain summary and SHA-256 digest for cache binding."""
        records = self.list_circulars()
        by_id = {r.circular_id: r for r in records}
        epoch = self.get_acl_epoch().acl_epoch
        active_ids = tuple(r.circular_id for r in records if r.status == "ACTIVE")
        obsolete_ids = tuple(r.circular_id for r in records if r.status != "ACTIVE")
        replacements: dict[str, str] = {}
        for rec in records:
            if rec.superseded_by is not None:
                term = resolve_terminal_replacement(rec.circular_id, by_id)
                if term is not None:
                    replacements[rec.circular_id] = term
        chain_digest = canonical_digest(
            {
                "acl_epoch": epoch,
                "circulars": [(r.circular_id, r.status, r.superseded_by, r.rev_digest) for r in records],
            }
        )
        return RevisionChainSummary(
            acl_epoch=epoch,
            rev_chain_digest=chain_digest,
            active_ids=active_ids,
            obsolete_ids=obsolete_ids,
            replacement_map=replacements,
        )

    def get_circular(self, circular_id: str) -> CircularRecord | None:
        """Fetch one hydrated circular record by ID, or None when absent."""
        row = self.vault.get_circular(circular_id)
        return hydrate_circular_record(row) if row is not None else None

    def resolve_applicable_versions(
        self,
        vessel_class: str,
        query_ts: str,
        society: str | None = None,
    ) -> ApplicableVersionResolution:
        """Resolve the currently effective circular versions governing a vessel class.

        Scope-closed directory lookup: parallel circulars for other vessel classes are
        invisible, closed old versions cannot shadow successors, and only circulars whose
        half-open UTC window contains ``query_ts`` are returned.
        """
        records = self.list_circulars()
        vessel_norm = vessel_class.strip().upper()
        society_norm = society.strip().upper() if society and society.strip() else None
        applicable = resolve_applicable_circulars(
            records=records,
            vessel_class=vessel_norm,
            query_ts=query_ts,
            society=society_norm,
        )
        versions = tuple(
            ApplicableVersion(
                circular_id=rec.circular_id,
                society=rec.society,
                title=rec.title,
                status=rec.status,
                effective_from=rec.effective_from,
                effective_until=rec.effective_until,
                allowed_vessel_classes=rec.allowed_vessel_classes,
                required_endorsement=rec.required_endorsement,
                clause_ids=tuple(c.clause_id for c in rec.clauses),
                superseded_by=rec.superseded_by,
            )
            for rec in applicable
        )
        ids = tuple(v.circular_id for v in versions)
        return ApplicableVersionResolution(
            vessel_class=vessel_norm,
            query_ts=query_ts,
            society=society_norm,
            applicable_versions=versions,
            applicable_circular_ids=ids,
            has_applicable_version=bool(versions),
        )
