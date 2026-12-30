from datetime import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
from typing import Any

from flask import Blueprint, after_this_request, g, jsonify, request, send_file

from backend.auth import require_admin, require_role
from backend.config_store import (
    get_catalog_backup_dir,
    get_config_path,
    get_state_path,
    load_config,
    load_state,
)
from backend.routes._deps import resolve_main_attr, resolve_runtime_dep
from backend.tape.session import TapeSession
from backend.utils.datetime import now_utc_iso
from backend.utils.responses import error_response, success_response
from backend.utils.validation import validate_data_tape_eligibility, validate_tape_identifier

maintenance_bp = Blueprint("maintenance", __name__)

_TIME_HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_VALID_MAINT_DAYS = {
    "monday": "monday",
    "tuesday": "tuesday",
    "wednesday": "wednesday",
    "thursday": "thursday",
    "friday": "friday",
    "saturday": "saturday",
    "sunday": "sunday",
    "mon": "monday",
    "tue": "tuesday",
    "wed": "wednesday",
    "thu": "thursday",
    "fri": "friday",
    "sat": "saturday",
    "sun": "sunday",
}


@maintenance_bp.route("/api/settings", methods=["GET"])
@require_role("viewer")
def get_settings():
    db = resolve_runtime_dep("db")
    redact = resolve_main_attr("_redact_sensitive_dict")
    settings = redact(db.get_settings())
    return success_response(data={"settings": settings})


@maintenance_bp.route("/api/settings", methods=["POST"])
@require_admin
def update_settings():
    db = resolve_runtime_dep("db")
    log_info = resolve_main_attr("log_info")
    try:
        data = request.json
        previous_verification = None
        if data and "verification_enabled" in data:
            previous_verification = db.get_bool_setting("verification_enabled", True)

        db.update_settings(data)

        if previous_verification is not None:
            current_verification = db.get_bool_setting("verification_enabled", True)
            if previous_verification != current_verification:
                log_info(
                    f"Verification setting changed from {previous_verification} to {current_verification}",
                    "settings",
                )
                audit_entry = {
                    "action": "VERIFICATION_TOGGLE",
                    "previous": previous_verification,
                    "current": current_verification,
                    "timestamp": now_utc_iso(),
                    "user": getattr(getattr(g, "session", None), "username", "unknown"),
                    "ip": request.remote_addr,
                }
                db.add_audit_log(audit_entry)

        return success_response(message="Settings updated")
    except Exception as e:
        return error_response(message=str(e))


@maintenance_bp.route("/api/database/info")
@require_role("viewer")
def get_database_info():
    db = resolve_runtime_dep("db")
    try:
        config = load_config()
        state = load_state()
        configured_path = state.get("DB_PATH") or config.get("DB_PATH", db.db_path)
        return success_response(
            data={
                "database": {
                    "path": db.db_path,
                    "configured_path": configured_path,
                    "config_path": get_config_path(),
                    "state_path": get_state_path(),
                }
            }
        )
    except Exception as e:
        return error_response(message=str(e))


@maintenance_bp.route("/api/locks")
@require_role("viewer")
def get_locks():
    """Get current resource locks"""
    resource_lock_cls = resolve_main_attr("ResourceLock")
    return success_response(data={"locks": resource_lock_cls.get_status()})


@maintenance_bp.route("/api/maintenance/windows", methods=["GET"])
@require_role("viewer")
def get_maintenance_windows():
    """Get configured maintenance windows"""
    db = resolve_runtime_dep("db")
    try:
        windows = db.get_maintenance_windows()
        return success_response(data={"windows": windows})
    except Exception as e:
        return error_response(message=str(e))


@maintenance_bp.route("/api/maintenance/windows", methods=["POST"])
@require_role("operator")
def add_maintenance_window():
    """Add a maintenance window"""
    db = resolve_runtime_dep("db")
    log_info = resolve_main_attr("log_info")
    try:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return error_response(message="Request body must be a JSON object", code="invalid_request", status_code=400)

        name = data.get("name", "Maintenance")
        if not isinstance(name, str) or not name.strip():
            return error_response(message="name must be a non-empty string", code="invalid_request", status_code=400)

        start_time = data.get("start_time")
        end_time = data.get("end_time")
        if not isinstance(start_time, str) or not _TIME_HHMM_RE.fullmatch(start_time):
            return error_response(
                message="start_time must be a valid HH:MM time (00:00-23:59)",
                code="invalid_request",
                status_code=400,
            )
        if not isinstance(end_time, str) or not _TIME_HHMM_RE.fullmatch(end_time):
            return error_response(
                message="end_time must be a valid HH:MM time (00:00-23:59)",
                code="invalid_request",
                status_code=400,
            )

        recurring = data.get("recurring", False)
        if not isinstance(recurring, bool):
            return error_response(message="recurring must be a boolean", code="invalid_request", status_code=400)

        raw_days = data.get("days")
        if raw_days is None:
            normalized_days = []
        elif not isinstance(raw_days, list):
            return error_response(message="days must be a list of day strings", code="invalid_request", status_code=400)
        else:
            normalized_days = []
            for d in raw_days:
                if not isinstance(d, str):
                    return error_response(
                        message="days must contain only valid day strings",
                        code="invalid_request",
                        status_code=400,
                    )
                canonical = _VALID_MAINT_DAYS.get(d.strip().lower())
                if not canonical:
                    return error_response(
                        message=f"Invalid day '{d}'",
                        code="invalid_request",
                        status_code=400,
                    )
                normalized_days.append(canonical)

        window_id = db.add_maintenance_window(
            name=name.strip(),
            start_time=start_time,
            end_time=end_time,
            recurring=recurring,
            days=normalized_days,
        )
        if log_info:
            log_info(f"Added maintenance window: {name.strip()}", "system")
        return success_response(data={"window_id": window_id}, message="Maintenance window added")
    except Exception as e:
        return error_response(message=str(e))


@maintenance_bp.route("/api/maintenance/windows/<int:window_id>", methods=["DELETE"])
@require_role("operator")
def delete_maintenance_window(window_id):
    """Delete a maintenance window."""
    db = resolve_runtime_dep("db")
    log_info = resolve_main_attr("log_info")
    try:
        if not db.delete_maintenance_window(window_id):
            return error_response(message="Maintenance window not found", code="not_found", status_code=404)
        if hasattr(db, "add_audit_log"):
            try:
                actor = getattr(getattr(g, "session", None), "username", None) or "operator"
                db.add_audit_log(
                    action="maintenance.window_deleted",
                    username=actor,
                    message=f"Deleted maintenance window #{window_id}",
                    category="maintenance",
                    detail={"window_id": window_id},
                )
            except Exception:
                pass
        if log_info:
            log_info(f"Deleted maintenance window #{window_id}", "system")
        return success_response(message="Maintenance window deleted")
    except Exception as e:
        return error_response(message=str(e))


@maintenance_bp.route("/api/retention/status", methods=["GET"])
@require_role("viewer")
def get_retention_status():
    """Return GFS/rolling retention configuration and status."""
    db = resolve_runtime_dep("db")
    from backend.rolling_backup import RollingBackupEngine
    engine = RollingBackupEngine(db)
    return success_response(data={"retention": engine.get_rotation_status()})


@maintenance_bp.route("/api/retention/evaluate", methods=["POST"])
@require_role("operator")
def evaluate_retention():
    """Evaluate GFS retention policy (apply=true requires admin and is audited)."""
    db = resolve_runtime_dep("db")
    data = request.get_json(silent=True) or {}
    apply_changes = bool(data.get("apply", False))
    session = getattr(g, "session", None)
    if apply_changes and getattr(session, "role", None) != "admin":
        return error_response(message="Admin role required to apply retention changes", code="forbidden", status_code=403)
    from backend.rolling_backup import RollingBackupEngine
    engine = RollingBackupEngine(db)
    result = engine.evaluate_retention(apply=apply_changes)
    if apply_changes and hasattr(db, "add_audit_log"):
        try:
            actor = getattr(session, "username", None) or "admin"
            db.add_audit_log(
                action="retention.evaluated_applied",
                username=actor,
                message=f"Applied GFS retention: {len(result['transitioned_to_reclaimable'])} tape(s) marked reclaimable",
                category="retention",
                detail={"transitioned": result["transitioned_to_reclaimable"]},
            )
        except Exception:
            pass
    return success_response(data=result)


@maintenance_bp.route("/api/maintenance/active")
@require_role("viewer")
def is_maintenance_active():
    """Check if currently in a maintenance window"""
    db = resolve_runtime_dep("db")
    try:
        active = db.is_in_maintenance_window()
        return success_response(data={"active": active})
    except Exception as e:
        return error_response(message=str(e))


@maintenance_bp.route("/api/catalog/backup", methods=["POST"])
@require_role("operator")
def backup_catalog():
    """Create a backup of the catalog database"""
    db = resolve_runtime_dep("db")
    log_success = resolve_main_attr("log_success")
    log_error = resolve_main_attr("log_error")
    try:
        backup_dir = Path(get_catalog_backup_dir())
        backup_dir.mkdir(parents=True, exist_ok=True)

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = backup_dir / f"lto_backup_{timestamp}.db"

        db_path = Path(db.db_path)
        shutil.copy2(db_path, backup_path)

        backup_size = backup_path.stat().st_size
        original_size = db_path.stat().st_size

        if backup_size != original_size:
            backup_path.unlink()
            return error_response(message="Backup verification failed", detail="File size mismatch")

        checksum = hashlib.sha256(backup_path.read_bytes()).hexdigest()

        db.add_catalog_backup(
            {
                "path": str(backup_path),
                "timestamp": timestamp,
                "size": backup_size,
                "checksum": checksum,
            }
        )

        log_success(f"Catalog backup created: {backup_path.name}", "system")

        backups = sorted(backup_dir.glob("lto_backup_*.db"))
        if len(backups) > 10:
            for old_backup in backups[:-10]:
                old_backup.unlink()

        return success_response(
            data={"backup_path": str(backup_path), "size": backup_size, "checksum": checksum},
            message="Catalog backup created",
        )

    except Exception as e:
        log_error(f"Catalog backup failed: {e}", "system")
        return error_response(message=str(e))


@maintenance_bp.route("/api/catalog/backups")
@require_role("viewer")
def list_catalog_backups():
    """List available catalog backups"""
    db = resolve_runtime_dep("db")
    try:
        backups = db.get_catalog_backups()
        return success_response(data={"backups": backups})
    except Exception as e:
        return error_response(message=str(e))


@maintenance_bp.route("/api/catalog/restore", methods=["POST"])
@require_admin
def restore_catalog():
    """Restore catalog from a validated backup inside the catalog backup directory."""
    db = resolve_runtime_dep("db")
    log_warning = resolve_main_attr("log_warning")
    log_error = resolve_main_attr("log_error")
    try:
        data = request.get_json(silent=True) or {}
        raw_backup_path = data.get("backup_path")
        if not raw_backup_path or not isinstance(raw_backup_path, str):
            return error_response(message="Backup path is required", code="invalid_request", status_code=400)

        candidate = Path(raw_backup_path)
        if candidate.is_symlink():
            return error_response(message="Symlinked backup paths are not allowed", code="invalid_request", status_code=400)

        backup_dir = os.path.realpath(get_catalog_backup_dir())
        resolved_backup = os.path.realpath(raw_backup_path)
        if not resolved_backup.startswith(backup_dir + os.sep):
            return error_response(
                message="Backup path must reside inside the catalog backup directory",
                code="invalid_request",
                status_code=400,
            )

        backup_file = Path(resolved_backup)
        if not backup_file.is_file():
            return error_response(message="Backup file not found", code="not_found", status_code=404)

        expected_checksum = data.get("checksum")
        if expected_checksum:
            actual_checksum = hashlib.sha256(backup_file.read_bytes()).hexdigest()
            if not hmac.compare_digest(actual_checksum, str(expected_checksum)):
                return error_response(message="Checksum verification failed", code="invalid_checksum", status_code=400)

        check_conn = sqlite3.connect(str(backup_file))
        try:
            row = check_conn.execute("PRAGMA integrity_check").fetchone()
            if not row or row[0] != "ok":
                return error_response(message="Backup database failed integrity check", code="corrupt_backup", status_code=400)
        finally:
            check_conn.close()

        db_path = Path(db.db_path)
        safety_backup = db_path.with_name(
            f'{db_path.name}.pre_restore_{datetime.now().strftime("%Y%m%d_%H%M%S")}'
        )
        shutil.copy2(db_path, safety_backup)
        db.replace_from_backup(str(backup_file))

        log_warning(f"Catalog restored from: {backup_file.name}", "system")
        return success_response(
            data={"safety_backup": str(safety_backup)},
            message="Catalog restored. Restart recommended.",
        )

    except Exception as e:
        log_error(f"Catalog restore failed: {e}", "system")
        return error_response(message="Catalog restore failed")


@maintenance_bp.route("/api/catalog/rebuild-index", methods=["POST"])
@require_admin
def rebuild_catalog_index():
    """Rebuild the catalog search index (FTS)."""
    db = resolve_runtime_dep("db")
    log_info = resolve_main_attr("log_info")
    log_error = resolve_main_attr("log_error")
    try:
        db.rebuild_archived_files_fts()
        log_info("Catalog search index rebuilt", "system")
        return success_response(message="Catalog index rebuilt")
    except Exception as e:
        log_error(f"Catalog index rebuild failed: {e}", "system")
        return error_response(message=str(e))


@maintenance_bp.route("/api/catalog/rescan-tape", methods=["POST"])
@require_role("operator")
def rescan_tape_catalog():
    """Rescan a tape and rebuild catalog entries for it."""
    db = resolve_runtime_dep("db")
    tape_controller = resolve_runtime_dep("tape_controller")
    library_manager = resolve_runtime_dep("library_manager")
    log_info = resolve_main_attr("log_info")
    log_error = resolve_main_attr("log_error")
    try:
        data = request.get_json() or {}
        barcode = data.get("barcode")
        if not barcode:
            return error_response(message="barcode is required", code="missing_parameter", status_code=400)

        valid, error = validate_tape_identifier(barcode)
        if valid:
            valid, error = validate_data_tape_eligibility([barcode], db, "data")
        if not valid:
            return error_response(message=error, code="invalid_barcode", status_code=400)

        owner_id = f"rescan:{int(time.time() * 1000)}"
        added = 0
        session = TapeSession(
            tape_controller,
            barcode,
            "catalog_rescan",
            owner_id,
            drive=0,
            library_manager=library_manager,
            detail=barcode,
        )
        try:
            with session:
                mount_point = session.mount_point
                db.delete_archived_files_for_tape(barcode)

                for root, _, files in os.walk(mount_point):
                    for filename in files:
                        file_path = os.path.join(root, filename)
                        relative_path = os.path.relpath(file_path, mount_point)
                        try:
                            stat = os.stat(file_path)
                        except Exception:
                            continue

                        tape_position = None
                        try:
                            result = subprocess.run(
                                ["getfattr", "-n", "user.ltfs.startblock", "--only-values", file_path],
                                capture_output=True,
                                text=True,
                                timeout=5,
                            )
                            if result.returncode == 0 and result.stdout.strip():
                                tape_position = int(result.stdout.strip())
                        except Exception:
                            tape_position = None

                        db.add_archived_file(
                            job_id=None,
                            tape_barcode=barcode,
                            file_path=relative_path,
                            file_path_on_tape=relative_path,
                            file_size=stat.st_size,
                            checksum=None,
                            tape_position=tape_position,
                        )
                        added += 1
        except RuntimeError as res_err:
            if not session.reserved:
                return error_response(message=str(res_err) or "Drive 0 is busy", code="drive_busy", status_code=409)
            raise

        db.rebuild_archived_files_fts()
        log_info(f"Catalog rescan complete for {barcode}: {added} files", "system")
        return success_response(data={"files_added": added}, message=f"Catalog rescan complete: {added} files added")
    except Exception as e:
        log_error(f"Catalog rescan failed: {e}", "system")
        return error_response(message=str(e))


@maintenance_bp.route("/api/config/export")
@require_admin
def export_config():
    """Export all configuration as JSON"""
    db = resolve_runtime_dep("db")
    autopilot = resolve_runtime_dep("autopilot")
    hardware_availability = resolve_runtime_dep("hardware_availability") or {}
    log_info = resolve_main_attr("log_info")
    make_error = resolve_main_attr("_make_error_response")
    try:
        def _redact_sensitive(payload: Any) -> Any:
            if isinstance(payload, dict):
                redacted = {}
                for key, value in payload.items():
                    lowered = str(key).lower()
                    if any(token in lowered for token in ("password", "secret", "api_key", "apikey", "token", "private_key")):
                        continue
                    if isinstance(value, str) and value.lstrip().startswith("{"):
                        try:
                            parsed = json.loads(value)
                            if isinstance(parsed, dict):
                                redacted[key] = json.dumps(_redact_sensitive(parsed))
                                continue
                        except Exception:
                            pass
                    redacted[key] = _redact_sensitive(value)
                return redacted
            if isinstance(payload, list):
                return [_redact_sensitive(item) for item in payload]
            return payload

        runtime_config = {}
        runtime_config_error = None
        try:
            runtime_config = _redact_sensitive(load_config())
        except PermissionError as exc:
            runtime_config_error = str(exc)

        runtime_state = load_state()
        settings = db.get_settings() if db else {}
        schedules = db.get_schedules() if db else []
        tape_aliases = db.get_tape_aliases() if db else {}
        maintenance_windows = db.get_maintenance_windows() if db else []
        credentials_metadata = []
        if db:
            for credential in db.list_credentials():
                credentials_metadata.append(
                    {
                        "name": credential.get("name") or "",
                        "display_name": credential.get("display_name") or "",
                        "type": credential.get("type") or "",
                        "domain": credential.get("domain") or "",
                        "smb_path": credential.get("smb_path") or "",
                        "has_password": bool(credential.get("password_encrypted")),
                        "created_at": credential.get("created_at"),
                        "updated_at": credential.get("updated_at"),
                    }
                )

        hardware_available = hardware_availability.get("hardware_available", False)
        hardware_reason = hardware_availability.get("hardware_reason") or "Tape hardware unavailable"
        build_info = {
            "version": os.environ.get("FOSSILSAFE_VERSION") or "unknown",
        }
        if os.environ.get("FOSSILSAFE_BUILD"):
            build_info["build"] = os.environ.get("FOSSILSAFE_BUILD")
        if os.environ.get("FOSSILSAFE_BUILD_SHA"):
            build_info["build_sha"] = os.environ.get("FOSSILSAFE_BUILD_SHA")

        autopilot_settings = {
            "available": False,
        }
        if autopilot is not None:
            autopilot_settings = {
                "available": True,
                "auto_resolve_enabled": autopilot.auto_resolve_enabled,
                "destructive_automation_enabled": autopilot.destructive_automation_enabled,
            }

        config = {
            "version": "1.0",
            "exported_at": now_utc_iso(),
            "build": build_info,
            "config_path": get_config_path(),
            "state_path": get_state_path(),
            "runtime_config": runtime_config,
            "runtime_config_error": runtime_config_error,
            "runtime_state": runtime_state,
            "settings": _redact_sensitive(settings),
            "schedules": schedules,
            "tape_aliases": tape_aliases,
            "maintenance_windows": maintenance_windows,
            "credentials_metadata": credentials_metadata,
            "hardware": {
                "available": hardware_available,
                "reason": None if hardware_available else hardware_reason,
            },
            "autopilot_settings": autopilot_settings,
        }

        filename = f'fossilsafe_config_{datetime.now().strftime("%Y%m%d")}.json'
        export_path = tempfile.NamedTemporaryFile(delete=False, suffix=".json").name
        with open(export_path, "w") as f:
            json.dump(config, f, indent=2)

        log_info("Configuration exported", "system")

        @after_this_request
        def _cleanup_config_export(response):
            try:
                if os.path.exists(export_path):
                    os.unlink(export_path)
            except OSError:
                pass
            return response

        return send_file(
            export_path,
            as_attachment=True,
            download_name=filename,
            mimetype="application/json",
        )
    except Exception as e:
        return make_error(
            "config_export_failed",
            "Configuration export failed",
            500,
            str(e),
        )


@maintenance_bp.route("/api/config/import", methods=["POST"])
@require_admin
def import_config():
    """Import configuration from JSON"""
    db = resolve_runtime_dep("db")
    autopilot = resolve_runtime_dep("autopilot")
    log_info = resolve_main_attr("log_info")
    try:
        if "file" in request.files:
            file = request.files["file"]
            try:
                config = json.load(file)
            except (ValueError, UnicodeDecodeError):
                return jsonify({"success": False, "error": "Invalid JSON in config file"}), 400
        else:
            config = request.get_json(silent=True)

        if not isinstance(config, dict) or not config.get("version"):
            return jsonify({"success": False, "error": "Invalid config file"}), 400

        if "settings" in config and not isinstance(config["settings"], dict):
            return jsonify({"success": False, "error": "settings must be an object"}), 400
        if "tape_aliases" in config and not isinstance(config["tape_aliases"], dict):
            return jsonify({"success": False, "error": "tape_aliases must be an object"}), 400
        if "schedules" in config:
            if not isinstance(config["schedules"], list) or not all(isinstance(s, dict) for s in config["schedules"]):
                return jsonify({"success": False, "error": "schedules must be a list of objects"}), 400
        if "maintenance_windows" in config:
            if not isinstance(config["maintenance_windows"], list) or not all(isinstance(w, dict) for w in config["maintenance_windows"]):
                return jsonify({"success": False, "error": "maintenance_windows must be a list of objects"}), 400
        if "autopilot_settings" in config and not isinstance(config["autopilot_settings"], dict):
            return jsonify({"success": False, "error": "autopilot_settings must be an object"}), 400

        imported = []

        if "settings" in config:
            for key, value in config["settings"].items():
                db.set_setting(key, value)
            imported.append("settings")

        if "schedules" in config:
            for schedule in config["schedules"]:
                try:
                    db.add_schedule(schedule)
                except (sqlite3.IntegrityError, ValueError, KeyError, TypeError):
                    pass
            imported.append("schedules")

        if "tape_aliases" in config:
            for barcode, alias in config["tape_aliases"].items():
                try:
                    db.update_tape_alias(barcode, alias)
                except (sqlite3.Error, ValueError, TypeError):
                    pass
            imported.append("tape_aliases")

        if "maintenance_windows" in config:
            for window in config["maintenance_windows"]:
                try:
                    db.add_maintenance_window(
                        window["name"],
                        window["start_time"],
                        window["end_time"],
                        window.get("recurring", False),
                        window.get("days", []),
                    )
                except (sqlite3.IntegrityError, ValueError, KeyError, TypeError):
                    pass
            imported.append("maintenance_windows")

        if "autopilot_settings" in config:
            ap_settings = config["autopilot_settings"]
            if "auto_resolve_enabled" in ap_settings and autopilot is not None:
                autopilot.set_auto_resolve(ap_settings["auto_resolve_enabled"])
            imported.append("autopilot_settings")

        if log_info:
            log_info(f"Configuration imported: {', '.join(imported)}", "system")
        return jsonify({"success": True, "imported": imported})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500
