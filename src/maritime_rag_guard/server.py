"""Standard library ThreadingHTTPServer exposing maritime_rag_guard JSON endpoints."""

from __future__ import annotations

import argparse
import json
import os
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from maritime_rag_guard.cli import MaritimeGuardPipeline, run_degraded_scenario, run_demo_scenario
from maritime_rag_guard.core.maritime_wal import MaritimeGuardError

RouteFn = Callable[[MaritimeGuardPipeline, dict[str, str], dict[str, Any]], tuple[int, dict[str, Any]]]


def _h_healthz(p: MaritimeGuardPipeline, _params: dict[str, str], _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    chain = p.rev_index.chain_summary()
    return int(HTTPStatus.OK), {
        "status": "ok",
        "service": "maritime_rag_guard",
        "acl_epoch": chain.acl_epoch,
        "rev_chain_digest": chain.rev_chain_digest,
    }


def _h_routes(_p: MaritimeGuardPipeline, _params: dict[str, str], _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return int(HTTPStatus.OK), {
        "routes": [{"method": m, "pattern": pat.pattern} for m, pat, _ in MARITIME_ROUTES]
    }


def _h_normalize_dialog(p: MaritimeGuardPipeline, _params: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    bundle = p.dialog_norm.normalize_turns(
        session_id=str(body.get("session_id", "http-session")),
        turns=list(body.get("turns", [])),
    )
    return int(HTTPStatus.OK), bundle.to_dict()


def _h_list_circulars(p: MaritimeGuardPipeline, _params: dict[str, str], _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return int(HTTPStatus.OK), {
        "acl_epoch": p.rev_index.get_acl_epoch().to_dict(),
        "circulars": [c.to_dict() for c in p.rev_index.list_circulars()],
    }


def _h_register_circular(p: MaritimeGuardPipeline, _params: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    rec = p.rev_index.register_circular(
        circular_id=str(body["circular_id"]),
        society=str(body["society"]),
        title=str(body["title"]),
        status=str(body.get("status", "ACTIVE")),
        superseded_by=body.get("superseded_by"),
        effective_from=str(body["effective_from"]),
        effective_until=str(body["effective_until"]),
        allowed_vessel_classes=list(body.get("allowed_vessel_classes", [])),
        required_endorsement=str(body.get("required_endorsement", "NONE")),
        clauses=list(body.get("clauses", [])),
    )
    return int(HTTPStatus.CREATED), rec.to_dict()


def _h_supersede_circular(p: MaritimeGuardPipeline, params: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    res = p.rev_index.supersede_circular(
        old_circular_id=params["circular_id"],
        new_circular_id=str(body["new_circular_id"]),
        expected_lock_version=int(body["expected_lock_version"]),
    )
    return int(HTTPStatus.OK), res


def _h_troubleshoot(p: MaritimeGuardPipeline, _params: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    sheet = p.qa_ledger.troubleshoot(
        session_id=str(body.get("session_id", "http-session")),
        vessel_class=str(body["vessel_class"]),
        endorsements=list(body.get("endorsements", [])),
        turns=list(body.get("turns", [])),
        query_ts=str(body.get("query_ts", "2026-12-05T11:00:00Z")),
        allowed_societies=list(body.get("allowed_societies", [])),
        record_ledger=bool(body.get("record_ledger", True)),
    )
    return int(HTTPStatus.OK), sheet.to_dict()


def _h_applicable_versions(p: MaritimeGuardPipeline, _params: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Resolve the effective circular versions governing a vessel class at query time."""
    society = body.get("society")
    resolution = p.rev_index.resolve_applicable_versions(
        vessel_class=str(body["vessel_class"]),
        query_ts=str(body.get("query_ts", "2026-12-05T11:00:00Z")),
        society=str(society) if society else None,
    )
    return int(HTTPStatus.OK), resolution.to_dict()


def _h_list_sheets(p: MaritimeGuardPipeline, _params: dict[str, str], _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return int(HTTPStatus.OK), {"sheets": p.qa_ledger.recent_sheets(limit=25)}


def _h_replay_sheet(p: MaritimeGuardPipeline, params: dict[str, str], _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    comp = p.qa_ledger.replay_sheet(params["sheet_id"])
    return int(HTTPStatus.OK), comp.to_dict()


def _h_demo(p: MaritimeGuardPipeline, _params: dict[str, str], _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return int(HTTPStatus.OK), run_demo_scenario(p)


def _h_degraded(p: MaritimeGuardPipeline, _params: dict[str, str], _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return int(HTTPStatus.OK), run_degraded_scenario(p)


MARITIME_ROUTES: tuple[tuple[str, re.Pattern[str], RouteFn], ...] = (
    ("GET", re.compile(r"^/healthz$"), _h_healthz),
    ("GET", re.compile(r"^/routes$"), _h_routes),
    ("POST", re.compile(r"^/api/dialog/normalize$"), _h_normalize_dialog),
    ("GET", re.compile(r"^/api/circulars$"), _h_list_circulars),
    ("POST", re.compile(r"^/api/circulars$"), _h_register_circular),
    ("POST", re.compile(r"^/api/circulars/(?P<circular_id>[A-Za-z0-9._-]+)/supersede$"), _h_supersede_circular),
    ("POST", re.compile(r"^/api/troubleshoot$"), _h_troubleshoot),
    ("POST", re.compile(r"^/api/circulars/applicable-versions$"), _h_applicable_versions),
    ("GET", re.compile(r"^/api/sheets$"), _h_list_sheets),
    ("POST", re.compile(r"^/api/sheets/(?P<sheet_id>[A-Za-z0-9._-]+)/replay$"), _h_replay_sheet),
    ("POST", re.compile(r"^/api/demo$"), _h_demo),
    ("POST", re.compile(r"^/api/degraded$"), _h_degraded),
)


class MaritimeHttpRouter:
    """Request dispatcher wrapping MaritimeGuardPipeline for HTTP serving and direct calls."""

    def __init__(self, db_path: str | Path, policy_path: str | Path | None = None) -> None:
        self.pipeline = MaritimeGuardPipeline(db_path=db_path, policy_path=policy_path)

    def dispatch_json(self, method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        clean = path.split("?", 1)[0]
        body = payload or {}
        for route_method, pat, fn in MARITIME_ROUTES:
            if route_method != method.upper():
                continue
            match = pat.match(clean)
            if match is not None:
                try:
                    return fn(self.pipeline, match.groupdict(), body)
                except MaritimeGuardError as exc:
                    status = HTTPStatus.CONFLICT if "CONFLICT" in exc.code or "OVERLAP" in exc.code else HTTPStatus.BAD_REQUEST
                    return int(status), {"error": exc.code, "message": exc.message, "context": exc.context}
                except (KeyError, TypeError, ValueError) as exc:
                    return int(HTTPStatus.BAD_REQUEST), {"error": "INVALID_REQUEST", "message": str(exc)}
        return int(HTTPStatus.NOT_FOUND), {"error": "ROUTE_NOT_FOUND", "path": clean}


def build_maritime_server(host: str, port: int, router: MaritimeHttpRouter) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer bound to (host, port)."""

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send(self, status_code: int, data: dict[str, Any]) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            code, data = router.dispatch_json("GET", self.path, {})
            self._send(code, data)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8")) if raw.strip() else {}
            except json.JSONDecodeError as exc:
                self._send(int(HTTPStatus.BAD_REQUEST), {"error": "INVALID_JSON", "message": str(exc)})
                return
            code, data = router.dispatch_json("POST", self.path, payload)
            self._send(code, data)

    return ThreadingHTTPServer((host, port), _Handler)


def main(argv: list[str] | None = None) -> int:
    """Start maritime_rag_guard ThreadingHTTPServer."""
    parser = argparse.ArgumentParser(description="maritime_rag_guard HTTP server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("MARITIME_RAG_PORT", "18418")))
    parser.add_argument("--db", default=os.environ.get("MARITIME_RAG_DB", "/tmp/maritime_rag_guard.sqlite3"))
    parser.add_argument("--policy", default=os.environ.get("MARITIME_GUARD_POLICY", ""))
    args = parser.parse_args(argv)
    router = MaritimeHttpRouter(db_path=args.db, policy_path=args.policy or None)
    srv = build_maritime_server(args.host, args.port, router)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
