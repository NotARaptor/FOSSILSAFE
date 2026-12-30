"""REST API routes for Verified Move capabilities, quarantine queue, and controls."""

from __future__ import annotations

from flask import Blueprint, current_app, g, request

from backend.auth import require_role
from backend.routes._deps import resolve_runtime_dep
from backend.services.move_service import (
    ALLOW_VERIFIED_MOVE_SETTING,
    MovePolicyError,
    MoveService,
    UNSUPPORTED_MOVE_BACKENDS,
)
from backend.utils.responses import error_response, success_response

move_bp = Blueprint("move", __name__)


def _get_move_service():
    svc = getattr(current_app, "move_service", None)
    if svc is not None:
        return svc
    db = resolve_runtime_dep("db")
    if not db:
        return None
    svc = MoveService(db)
    current_app.move_service = svc
    return svc


def _actor() -> str:
    return getattr(getattr(g, "session", None), "username", None) or "admin"


@move_bp.route("/api/move/capabilities", methods=["GET"])
@require_role("operator")
def get_move_capabilities():
    """Report Verified Move eligibility and kernel primitive diagnostics for a source."""
    db = resolve_runtime_dep("db")
    svc = _get_move_service()
    if not db or not svc:
        return error_response("Move service unavailable", status_code=503)
    source_path = (request.args.get("source_path") or "").strip()
    source_type = (request.args.get("source_type") or "local").strip().lower()
    if source_path and source_type not in UNSUPPORTED_MOVE_BACKENDS:
        from backend.utils.validation import validate_local_path
        ok_path, path_err = validate_local_path(source_path)
        if not ok_path:
            return error_response(path_err or "Invalid source path", code="invalid_path", status_code=400)
    global_enabled = str(db.get_setting(ALLOW_VERIFIED_MOVE_SETTING, "false")).strip().lower() == "true"
    paused = svc.is_purge_paused() if hasattr(svc, "is_purge_paused") else False
    if source_type in UNSUPPORTED_MOVE_BACKENDS:
        return success_response(data={
            "supported": False,
            "source_type": source_type,
            "source_path": source_path,
            "allow_verified_move": global_enabled,
            "purge_paused": paused,
            "reason": f"Backend '{source_type}' lacks atomic non-overwriting rename and writer-lease primitives",
            "unsupported_backends": sorted(UNSUPPORTED_MOVE_BACKENDS),
        })
    report = svc.probe_capabilities(source_path, source_type=source_type) if source_path else None
    if report is None:
        return success_response(data={
            "supported": False,
            "source_type": source_type,
            "source_path": source_path,
            "allow_verified_move": global_enabled,
            "purge_paused": paused,
            "reason": "Provide source_path to probe local filesystem primitives",
            "unsupported_backends": sorted(UNSUPPORTED_MOVE_BACKENDS),
        })
    if hasattr(report, "__dict__"):
        payload = dict(report.__dict__)
    elif isinstance(report, dict):
        payload = dict(report)
    else:
        payload = {"supported": bool(report)}
    payload.update({
        "allow_verified_move": global_enabled,
        "purge_paused": paused,
        "unsupported_backends": sorted(UNSUPPORTED_MOVE_BACKENDS),
    })
    return success_response(data=payload)


@move_bp.route("/api/move/quarantine", methods=["GET"])
@require_role("viewer")
def list_quarantine_queue():
    """List Verified Move ledger and grace-period quarantine queue entries."""
    svc = _get_move_service()
    if not svc:
        return error_response("Move service unavailable", status_code=503)
    job_id = request.args.get("job_id", type=int)
    state = (request.args.get("state") or "").strip() or None
    limit = max(1, min(int(request.args.get("limit", 200) or 200), 1000))
    entries = svc.list_quarantine_entries(job_id=job_id, state=state, limit=limit)
    return success_response(data={
        "entries": entries,
        "purge_paused": svc.is_purge_paused(),
        "allow_verified_move": svc.is_globally_enabled(),
    })


@move_bp.route("/api/move/quarantine/<int:entry_id>/rollback", methods=["POST"])
@require_role("admin")
def rollback_quarantine_entry(entry_id: int):
    """Safely restore a quarantined file to its original path without overwriting replacements."""
    svc = _get_move_service()
    if not svc:
        return error_response("Move service unavailable", status_code=503)
    try:
        result = svc.rollback_entry(entry_id, operator=_actor())
        return success_response(data=result, message="Rollback processed")
    except LookupError as exc:
        return error_response(str(exc), code="not_found", status_code=404)
    except Exception as exc:
        return error_response(str(exc), code="rollback_failed", status_code=400)


@move_bp.route("/api/move/quarantine/job/<int:job_id>/abort", methods=["POST"])
@require_role("admin")
def abort_job_quarantine(job_id: int):
    """Abort pending grace-period purges for a job and attempt safe rollback."""
    svc = _get_move_service()
    if not svc:
        return error_response("Move service unavailable", status_code=503)
    try:
        result = svc.abort_job_quarantine(job_id, operator=_actor())
        return success_response(data=result, message="Job quarantine aborted")
    except Exception as exc:
        return error_response(str(exc), code="abort_failed", status_code=400)


@move_bp.route("/api/move/quarantine/purge-due", methods=["POST"])
@require_role("admin")
def purge_due_quarantine():
    """Run Stage C re-verification and purge expired grace-period entries (honors pause/kill-switch)."""
    svc = _get_move_service()
    if not svc:
        return error_response("Move service unavailable", status_code=503)
    try:
        result = svc.purge_due_entries(operator=_actor())
        return success_response(data=result)
    except MovePolicyError as exc:
        return error_response(str(exc), code="move_disabled", status_code=403)
    except Exception as exc:
        return error_response(str(exc), code="purge_failed", status_code=400)


@move_bp.route("/api/move/pause", methods=["POST"])
@require_role("admin")
def pause_move_purge():
    """Pause automated or triggered Verified Move grace-period purging."""
    svc = _get_move_service()
    if not svc:
        return error_response("Move service unavailable", status_code=503)
    svc.set_purge_paused(True, operator=_actor())
    return success_response(data={"purge_paused": True}, message="Verified Move purging paused")


@move_bp.route("/api/move/resume", methods=["POST"])
@require_role("admin")
def resume_move_purge():
    """Resume Verified Move grace-period purging (global kill-switch still applies)."""
    svc = _get_move_service()
    if not svc:
        return error_response("Move service unavailable", status_code=503)
    svc.set_purge_paused(False, operator=_actor())
    return success_response(data={"purge_paused": False}, message="Verified Move purging resumed")


@move_bp.route("/api/move/audit", methods=["GET"])
@require_role("viewer")
def get_move_audit():
    """Return hash-chained audit events related to Verified Move operations."""
    db = resolve_runtime_dep("db")
    if not db:
        return error_response("Database unavailable", status_code=503)
    limit = max(1, min(int(request.args.get("limit", 100) or 100), 500))
    rows = db._get_conn().execute(
        "SELECT * FROM audit_log WHERE action LIKE 'move.%' OR category = 'move' ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return success_response(data={"events": [dict(r) for r in rows]})
