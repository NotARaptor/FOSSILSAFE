from datetime import datetime
import sqlite3

from flask import Blueprint, request

from backend.auth import require_admin, require_role
from backend.routes._deps import resolve_main_attr, resolve_runtime_dep
from backend.utils.responses import error_response, success_response

autopilot_bp = Blueprint("autopilot", __name__)


@autopilot_bp.route("/api/autopilot/status")
@require_role("viewer")
def get_autopilot_status():
    """Get complete autopilot status"""
    try:
        ensure_autopilot = resolve_main_attr("_ensure_autopilot_available")
        unavailable = ensure_autopilot()
        if unavailable:
            return unavailable
        autopilot = resolve_runtime_dep("autopilot")
        return success_response(data={"status": autopilot.get_status()})
    except Exception as e:
        return error_response(message=str(e))


@autopilot_bp.route("/api/autopilot/next-action")
@require_role("viewer")
def get_next_action_api():
    """Get the next required operator action"""
    try:
        ensure_autopilot = resolve_main_attr("_ensure_autopilot_available")
        unavailable = ensure_autopilot()
        if unavailable:
            return unavailable
        autopilot = resolve_runtime_dep("autopilot")
        return success_response(data={"action": autopilot.get_next_action()})
    except Exception as e:
        return error_response(message=str(e))


@autopilot_bp.route("/api/autopilot/settings", methods=["GET"])
@require_role("viewer")
def get_autopilot_settings():
    """Get autopilot settings"""
    try:
        ensure_autopilot = resolve_main_attr("_ensure_autopilot_available")
        unavailable = ensure_autopilot()
        if unavailable:
            return unavailable
        autopilot = resolve_runtime_dep("autopilot")
        return success_response(
            data={
                "settings": {
                    "auto_resolve_enabled": autopilot.auto_resolve_enabled,
                    "destructive_automation_enabled": autopilot.destructive_automation_enabled,
                    "max_retries": autopilot.max_retries,
                    "retry_backoff_base": autopilot.retry_backoff_base,
                }
            }
        )
    except Exception as e:
        return error_response(message=str(e))


@autopilot_bp.route("/api/autopilot/settings", methods=["POST"])
@require_admin
def update_autopilot_settings():
    """Update autopilot settings"""
    try:
        ensure_autopilot = resolve_main_attr("_ensure_autopilot_available")
        unavailable = ensure_autopilot()
        if unavailable:
            return unavailable
        autopilot = resolve_runtime_dep("autopilot")
        log_warning = resolve_main_attr("log_warning")
        data = request.json
        if not isinstance(data, dict):
            return error_response(message="Invalid settings payload", code="invalid_request", status_code=400)

        if "auto_resolve_enabled" in data:
            autopilot.set_auto_resolve(data["auto_resolve_enabled"])

        if "destructive_automation_enabled" in data:
            log_warning(f"Destructive automation setting changed to: {data['destructive_automation_enabled']}", "autopilot")
            autopilot.set_destructive_automation(data["destructive_automation_enabled"])

        return success_response(message="Autopilot settings updated")
    except Exception as e:
        return error_response(message=str(e))


@autopilot_bp.route("/api/autopilot/alerts")
@require_role("viewer")
def get_autopilot_alerts():
    """Get autopilot alerts"""
    try:
        db = resolve_runtime_dep("db")
        acknowledged = request.args.get("acknowledged", "false").lower() == "true"
        alerts = db.get_autopilot_alerts(acknowledged=acknowledged)
        return success_response(data={"alerts": alerts})
    except Exception as e:
        return error_response(message=str(e))


@autopilot_bp.route("/api/autopilot/alerts/<alert_id>/acknowledge", methods=["POST"])
@require_role("operator")
def acknowledge_alert(alert_id):
    """Acknowledge an alert"""
    try:
        ensure_autopilot = resolve_main_attr("_ensure_autopilot_available")
        unavailable = ensure_autopilot()
        if unavailable:
            return unavailable
        autopilot = resolve_runtime_dep("autopilot")
        autopilot.acknowledge_alert(alert_id)
        return success_response(message="Alert acknowledged")
    except Exception as e:
        return error_response(message=str(e))


@autopilot_bp.route("/api/autopilot/actions")
@require_role("viewer")
def get_autopilot_actions():
    """Get recent autopilot actions"""
    try:
        db = resolve_runtime_dep("db")
        limit = request.args.get("limit", 50, type=int)
        actions = db.get_recent_autopilot_actions(limit=limit)
        return success_response(data={"actions": actions})
    except Exception as e:
        return error_response(message=str(e))


@autopilot_bp.route("/api/status/banner")
@require_role("viewer")
def get_status_banner():
    """Get global status for status banner"""
    try:
        db = resolve_runtime_dep("db")
        tape_controller = resolve_runtime_dep("tape_controller")
        scheduler = resolve_runtime_dep("scheduler")
        log_warning = resolve_main_attr("log_warning")

        status = {
            "library": {"status": "unknown", "message": ""},
            "drive": {"status": "unknown", "message": ""},
            "scheduler": {"status": "unknown", "message": ""},
            "last_backup": {"status": "unknown", "message": ""},
            "alerts": [],
        }

        try:
            if tape_controller.is_online():
                status["library"] = {"status": "ok", "message": "Online"}
            else:
                status["library"] = {"status": "error", "message": "Offline"}
                status["alerts"].append({"level": "error", "message": "Tape library is offline"})
        except (RuntimeError, OSError, TimeoutError) as e:
            log_warning(f"Library status check failed: {e}", "hardware")
            status["library"] = {"status": "error", "message": f"Cannot connect: {type(e).__name__}"}

        try:
            drive_status = tape_controller.get_drive_status()
            if drive_status.get("available"):
                status["drive"] = {"status": "ok", "message": "Available"}
            elif drive_status.get("in_use"):
                status["drive"] = {"status": "warning", "message": f"In use: {drive_status.get('loaded_tape', 'tape')}"}
            else:
                status["drive"] = {"status": "error", "message": "Unavailable"}
        except (RuntimeError, OSError, TimeoutError) as e:
            log_warning(f"Drive status check failed: {e}", "hardware")
            status["drive"] = {"status": "unknown", "message": f"Error: {type(e).__name__}"}

        if scheduler.is_running():
            next_job = scheduler.get_next_scheduled()
            if next_job:
                status["scheduler"] = {"status": "ok", "message": f"Next: {next_job['name']}"}
            else:
                status["scheduler"] = {"status": "ok", "message": "Running (no jobs scheduled)"}
        else:
            status["scheduler"] = {"status": "error", "message": "Stopped"}
            status["alerts"].append({"level": "error", "message": "Scheduler is not running"})

        last_job = db.get_last_completed_job()
        if last_job:
            completed_at = datetime.fromisoformat(last_job["completed_at"]) if last_job.get("completed_at") else None
            if completed_at:
                age = datetime.now() - completed_at
                if age.days > 7:
                    status["last_backup"] = {"status": "warning", "message": f"{age.days} days ago"}
                    status["alerts"].append({"level": "warning", "message": f"No backup in {age.days} days"})
                else:
                    status["last_backup"] = {"status": "ok", "message": completed_at.strftime("%Y-%m-%d %H:%M")}
        else:
            status["last_backup"] = {"status": "warning", "message": "No backups yet"}

        low_space_tapes = db.get_tapes_below_threshold(10)
        if low_space_tapes:
            status["alerts"].append(
                {"level": "warning", "message": f"{len(low_space_tapes)} tape(s) nearly full"}
            )

        statuses = [s["status"] for s in [status["library"], status["drive"], status["scheduler"], status["last_backup"]]]
        if "error" in statuses:
            status["overall"] = "error"
        elif "warning" in statuses:
            status["overall"] = "warning"
        else:
            status["overall"] = "ok"

        return success_response(data={"status": status})

    except Exception as e:
        return error_response(message=str(e))


@autopilot_bp.route("/api/banner")
@require_role("viewer")
def get_global_banner():
    """Get global status banner data for header display"""
    try:
        db = resolve_runtime_dep("db")
        tape_controller = resolve_runtime_dep("tape_controller")
        get_recovery_state = resolve_main_attr("_get_recovery_state")
        log_warning = resolve_main_attr("log_warning")

        banner = {
            "library_online": False,
            "library_state": "OFFLINE",
            "active_jobs": 0,
            "queued_jobs": 0,
            "critical_alerts": 0,
            "maintenance_mode": False,
            "last_backup": None,
            "warnings": [],
        }
        recovery_state = get_recovery_state()
        if recovery_state:
            banner["warnings"].append("Recovery required: unload tape to a chosen slot before continuing.")

        try:
            banner["library_state"] = tape_controller.get_library_state()
            banner["library_online"] = banner["library_state"] != "OFFLINE"
            if banner["library_state"] == "OFFLINE":
                banner["warnings"].append("Library offline")
            elif banner["library_state"] == "DEGRADED":
                banner["warnings"].append("Library degraded")
            elif banner["library_state"] == "BUSY":
                banner["warnings"].append("Library busy")
        except (RuntimeError, OSError, TimeoutError) as e:
            log_warning(f"Failed to check library status for banner: {e}", "banner")
            banner["warnings"].append("Cannot check library status")

        try:
            jobs = db.get_active_jobs()
            banner["active_jobs"] = len([j for j in jobs if j.get("status") == "running"])
            banner["queued_jobs"] = len([j for j in jobs if j.get("status") == "queued"])
        except (sqlite3.Error, OSError) as e:
            log_warning(f"Failed to get active jobs for banner: {e}", "banner")

        try:
            alerts = db.get_autopilot_alerts(acknowledged=False, level="error")
            banner["critical_alerts"] = len(alerts)
            if banner["critical_alerts"] > 0:
                banner["warnings"].append(f'{banner["critical_alerts"]} critical alert(s)')
        except (sqlite3.Error, OSError) as e:
            log_warning(f"Failed to get alerts for banner: {e}", "banner")

        try:
            banner["maintenance_mode"] = db.is_in_maintenance_window()
            if banner["maintenance_mode"]:
                banner["warnings"].append("Maintenance mode active")
        except (sqlite3.Error, OSError) as e:
            log_warning(f"Failed to check maintenance mode for banner: {e}", "banner")

        try:
            last_job = db.get_last_completed_job()
            if last_job and last_job.get("completed_at"):
                banner["last_backup"] = last_job["completed_at"]
                completed = datetime.fromisoformat(last_job["completed_at"])
                if (datetime.now() - completed).days > 7:
                    banner["warnings"].append(f"No backup in {(datetime.now() - completed).days} days")
        except (sqlite3.Error, OSError, ValueError) as e:
            log_warning(f"Failed to get last backup for banner: {e}", "banner")

        if banner["critical_alerts"] > 0 or not banner["library_online"]:
            banner["status"] = "error"
        elif len(banner["warnings"]) > 0:
            banner["status"] = "warning"
        else:
            banner["status"] = "ok"

        return success_response(data={"banner": banner})
    except Exception as e:
        return error_response(message=str(e))
