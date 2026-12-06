"""SQLite WAL persistence for classification circulars, vessel ACL epochs, and QA evidence sheets."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


class MaritimeGuardError(Exception):
    """Structured domain exception for ACL, circular revision, and WAL lock violations."""

    def __init__(self, code: str, message: str, context: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.context = context or {}


@dataclass(frozen=True)
class MaritimeGuardPolicy:
    """Policy parameters controlling RRF retrieval, IPS decay, grounding, and batch invariance."""

    engine_revision: str = "2026.12.2"
    society_namespace: str = "CCS_DNV_SOLAS"
    rrf_k: int = 60
    bm25_k1: float = 1.4
    bm25_b: float = 0.75
    ips_position_decay: float = 0.85
    top_k_clauses: int = 4
    min_grounded_overlap: float = 0.25
    softmax_temperature: float = 1.0
    batch_atol: float = 1e-6

    def digest(self) -> str:
        """Compute canonical SHA-256 hex digest of policy settings."""
        return canonical_digest(asdict(self))


def load_maritime_policy(policy_path: str | Path | None = None) -> MaritimeGuardPolicy:
    """Load MaritimeGuardPolicy from JSON file or return defaults."""
    if policy_path is None or str(policy_path).strip() == "":
        return MaritimeGuardPolicy()
    data = json.loads(Path(policy_path).read_text(encoding="utf-8"))
    return MaritimeGuardPolicy(
        engine_revision=str(data.get("engine_revision", "2026.12.2")),
        society_namespace=str(data.get("society_namespace", "CCS_DNV_SOLAS")),
        rrf_k=int(data.get("rrf_k", 60)),
        bm25_k1=float(data.get("bm25_k1", 1.4)),
        bm25_b=float(data.get("bm25_b", 0.75)),
        ips_position_decay=float(data.get("ips_position_decay", 0.85)),
        top_k_clauses=int(data.get("top_k_clauses", 4)),
        min_grounded_overlap=float(data.get("min_grounded_overlap", 0.25)),
        softmax_temperature=float(data.get("softmax_temperature", 1.0)),
        batch_atol=float(data.get("batch_atol", 1e-6)),
    )


def canonical_digest(obj: Any) -> str:
    """Compute SHA-256 digest over canonical sorted JSON."""
    serialized = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


def parse_iso_utc(raw_ts: str) -> datetime:
    """Parse ISO-8601 timestamp string into timezone-aware UTC datetime."""
    cleaned = raw_ts.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class MaritimeWalVault:
    """SQLite WAL vault managing circular revisions, ACL epoch locks, cache, and QA sheets."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._bootstrap_tables()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def atomic_tx(self) -> Iterator[sqlite3.Connection]:
        """Run database operations inside an atomic IMMEDIATE transaction."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _bootstrap_tables(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS acl_epochs (
                    namespace TEXT PRIMARY KEY,
                    acl_epoch INTEGER NOT NULL,
                    lock_version INTEGER NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS classification_circulars (
                    circular_id TEXT PRIMARY KEY,
                    society TEXT NOT NULL,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL,
                    lock_version INTEGER NOT NULL,
                    superseded_by TEXT,
                    effective_from TEXT NOT NULL,
                    effective_until TEXT NOT NULL,
                    allowed_classes_json TEXT NOT NULL,
                    required_endorsement TEXT NOT NULL,
                    clauses_json TEXT NOT NULL,
                    rev_digest TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS basis_cache (
                    cache_key TEXT PRIMARY KEY,
                    guard_digest TEXT NOT NULL,
                    sheet_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS qa_basis_ledger (
                    sheet_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    vessel_class TEXT NOT NULL,
                    acl_epoch INTEGER NOT NULL,
                    guard_digest TEXT NOT NULL,
                    sheet_json TEXT NOT NULL,
                    citations_digest TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                """
            )
        finally:
            conn.close()

    def ensure_acl_epoch(self, namespace: str) -> dict[str, Any]:
        """Ensure an ACL epoch row exists for namespace and return it."""
        with self.atomic_tx() as conn:
            row = conn.execute("SELECT * FROM acl_epochs WHERE namespace = ?", (namespace,)).fetchone()
            if row is not None:
                return dict(row)
            now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            conn.execute(
                "INSERT INTO acl_epochs (namespace, acl_epoch, lock_version, updated_at) VALUES (?, 1, 1, ?)",
                (namespace, now_iso),
            )
            created = conn.execute("SELECT * FROM acl_epochs WHERE namespace = ?", (namespace,)).fetchone()
            return dict(created)

    def get_acl_epoch(self, namespace: str) -> dict[str, Any]:
        """Fetch current ACL epoch metadata for namespace."""
        return self.ensure_acl_epoch(namespace)

    def upsert_circular(self, record: dict[str, Any]) -> None:
        """Insert or replace a classification circular record."""
        with self.atomic_tx() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO classification_circulars (
                    circular_id, society, title, status, lock_version, superseded_by,
                    effective_from, effective_until, allowed_classes_json,
                    required_endorsement, clauses_json, rev_digest, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["circular_id"],
                    record["society"],
                    record["title"],
                    record["status"],
                    record["lock_version"],
                    record.get("superseded_by"),
                    record["effective_from"],
                    record["effective_until"],
                    record["allowed_classes_json"],
                    record["required_endorsement"],
                    record["clauses_json"],
                    record["rev_digest"],
                    record["updated_at"],
                ),
            )

    def list_circulars(self) -> list[dict[str, Any]]:
        """Return all registered classification circulars sorted by circular_id."""
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM classification_circulars ORDER BY circular_id ASC").fetchall()
            return [dict(r) for r in rows]

    def get_circular(self, circular_id: str) -> dict[str, Any] | None:
        """Fetch one circular row by circular_id."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM classification_circulars WHERE circular_id = ?",
                (circular_id,),
            ).fetchone()
            return dict(row) if row is not None else None

    def supersede_circular_cas(
        self,
        old_circular_id: str,
        new_circular_id: str,
        expected_lock_version: int,
        namespace: str,
        changed_at: str,
    ) -> dict[str, Any]:
        """Atomically mark old_circular_id SUPERSEDED by new_circular_id and bump ACL epoch."""
        with self.atomic_tx() as conn:
            old_row = conn.execute(
                "SELECT * FROM classification_circulars WHERE circular_id = ?",
                (old_circular_id,),
            ).fetchone()
            if old_row is None:
                raise MaritimeGuardError(
                    "CIRCULAR_NOT_FOUND",
                    f"Unknown circular: {old_circular_id}",
                    {"circular_id": old_circular_id},
                )
            old_dict = dict(old_row)
            if int(old_dict["lock_version"]) != expected_lock_version:
                raise MaritimeGuardError(
                    "STALE_ACL_VERSION_CONFLICT",
                    f"Lock version mismatch for {old_circular_id}: expected {expected_lock_version}, actual {old_dict['lock_version']}",
                    {
                        "circular_id": old_circular_id,
                        "expected_lock_version": expected_lock_version,
                        "actual_lock_version": int(old_dict["lock_version"]),
                    },
                )
            conn.execute(
                """
                UPDATE classification_circulars
                SET status = 'SUPERSEDED', superseded_by = ?, lock_version = ?, updated_at = ?
                WHERE circular_id = ?
                """,
                (new_circular_id, expected_lock_version + 1, changed_at, old_circular_id),
            )
            epoch_row = conn.execute("SELECT * FROM acl_epochs WHERE namespace = ?", (namespace,)).fetchone()
            next_epoch = (int(epoch_row["acl_epoch"]) + 1) if epoch_row is not None else 2
            next_lock = (int(epoch_row["lock_version"]) + 1) if epoch_row is not None else 2
            conn.execute(
                """
                INSERT OR REPLACE INTO acl_epochs (namespace, acl_epoch, lock_version, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (namespace, next_epoch, next_lock, changed_at),
            )
            updated = conn.execute(
                "SELECT * FROM classification_circulars WHERE circular_id = ?",
                (old_circular_id,),
            ).fetchone()
            return {"updated_circular": dict(updated), "acl_epoch": next_epoch}

    def bump_acl_epoch_cas(self, namespace: str, expected_lock_version: int, changed_at: str) -> dict[str, Any]:
        """Increment ACL epoch under optimistic CAS lock verification."""
        with self.atomic_tx() as conn:
            row = conn.execute("SELECT * FROM acl_epochs WHERE namespace = ?", (namespace,)).fetchone()
            if row is None:
                raise MaritimeGuardError("ACL_NAMESPACE_NOT_FOUND", f"Unknown namespace: {namespace}")
            if int(row["lock_version"]) != expected_lock_version:
                raise MaritimeGuardError(
                    "STALE_ACL_VERSION_CONFLICT",
                    f"ACL lock mismatch: expected {expected_lock_version}, actual {row['lock_version']}",
                    {"expected": expected_lock_version, "actual": int(row["lock_version"])},
                )
            next_epoch = int(row["acl_epoch"]) + 1
            next_lock = expected_lock_version + 1
            conn.execute(
                "UPDATE acl_epochs SET acl_epoch = ?, lock_version = ?, updated_at = ? WHERE namespace = ?",
                (next_epoch, next_lock, changed_at, namespace),
            )
            updated = conn.execute("SELECT * FROM acl_epochs WHERE namespace = ?", (namespace,)).fetchone()
            return dict(updated)

    def get_cached_sheet(self, cache_key: str) -> dict[str, Any] | None:
        """Retrieve cached basis sheet by cache_key."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM basis_cache WHERE cache_key = ?", (cache_key,)).fetchone()
            return dict(row) if row is not None else None

    def put_cached_sheet(self, cache_key: str, guard_digest: str, sheet_json: str, created_at: str) -> None:
        """Store cached basis sheet bound to guard_digest."""
        with self.atomic_tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO basis_cache (cache_key, guard_digest, sheet_json, created_at) VALUES (?, ?, ?, ?)",
                (cache_key, guard_digest, sheet_json, created_at),
            )

    def evict_stale_cache(self, active_guard_digest: str) -> int:
        """Evict cached basis sheets whose guard_digest does not match active_guard_digest."""
        with self.atomic_tx() as conn:
            cur = conn.execute("DELETE FROM basis_cache WHERE guard_digest != ?", (active_guard_digest,))
            return cur.rowcount

    def insert_ledger_sheet(self, row_data: dict[str, Any]) -> None:
        """Persist a verified TroubleshootingBasisSheet into WAL ledger."""
        with self.atomic_tx() as conn:
            conn.execute(
                """
                INSERT INTO qa_basis_ledger (
                    sheet_id, session_id, vessel_class, acl_epoch,
                    guard_digest, sheet_json, citations_digest, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row_data["sheet_id"],
                    row_data["session_id"],
                    row_data["vessel_class"],
                    row_data["acl_epoch"],
                    row_data["guard_digest"],
                    row_data["sheet_json"],
                    row_data["citations_digest"],
                    row_data["recorded_at"],
                ),
            )

    def get_ledger_sheet(self, sheet_id: str) -> dict[str, Any] | None:
        """Fetch one ledger sheet row by sheet_id."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM qa_basis_ledger WHERE sheet_id = ?", (sheet_id,)).fetchone()
            return dict(row) if row is not None else None

    def list_ledger_sheets(self, limit: int = 25) -> list[dict[str, Any]]:
        """List recent QA basis ledger entries newest first."""
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM qa_basis_ledger ORDER BY rowid DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]
