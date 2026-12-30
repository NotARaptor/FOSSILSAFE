from datetime import timezone
from typing import Any, Dict

from flask import Blueprint, jsonify, request

from backend.auth import require_role
from backend.routes._deps import resolve_main_attr, resolve_runtime_dep
from backend.scheduler import BackupScheduler
from backend.utils.responses import error_response, success_response
from backend.utils.validation import (
    validate_data_tape_eligibility,
    validate_job_name,
    validate_local_path,
    validate_nfs_export,
    validate_nfs_server,
)

schedules_bp = Blueprint("schedules", __name__)


def _validate_schedule_source(source: Dict[str, Any], make_error: Any, validate_smb_path_fn: Any):
    source_type = (source.get("source_type") or "smb").strip().lower()
    source_path = source.get("source_path") or ""

    if source_type == "smb":
        if validate_smb_path_fn is not None:
            valid, error = validate_smb_path_fn(source_path)
        else:
            from backend.utils.validation import validate_smb_path as _validate_smb_path
            valid, error = _validate_smb_path(source_path)
        if not valid:
            return jsonify({"success": False, "error": error}), 400
        return None

    if source_type == "local":
        valid, error = validate_local_path(source_path)
        if not valid:
            return jsonify({"success": False, "error": error}), 400
        return None

    if source_type == "nfs":
        server = source.get("nfs_server") or ""
        export_path = source.get("nfs_export") or ""
        ok_srv, err_srv = validate_nfs_server(server)
        if not ok_srv:
            return jsonify({"success": False, "error": err_srv or "Invalid NFS server"}), 400
        ok_exp, err_exp = validate_nfs_export(export_path)
        if not ok_exp:
            return jsonify({"success": False, "error": err_exp or "Invalid NFS export path"}), 400
        return None

    msg = "Schedules support SMB, local and NFS sources"
    if make_error is not None:
        return make_error(
            "not_implemented",
            msg,
            501,
            f"Source type '{source_type}' is not implemented for schedules",
        )
    return error_response(message=msg, code="not_implemented", status_code=501)


def _validate_schedule_drive(raw_drive: Any, db: Any):
    if raw_drive is None:
        raw_drive = 0
    if isinstance(raw_drive, bool) or not isinstance(raw_drive, int):
        return None, error_response(
            message="Invalid drive selection: drive must be an integer",
            code="invalid_drive",
            status_code=400,
        )
    drive_count = int(db.get_setting("drive_count", 1))
    if raw_drive < 0 or raw_drive >= drive_count:
        return None, error_response(
            message=f"Invalid drive selection: {raw_drive}",
            code="invalid_drive",
            status_code=400,
        )
    return raw_drive, None


@schedules_bp.route("/api/schedules", methods=["GET"])
@require_role("viewer")
def get_schedules():
    db = resolve_runtime_dep("db")
    scheduler = resolve_runtime_dep("scheduler")
    schedules = db.get_schedules()
    for s in schedules:
        next_dt = None
        if s.get("enabled", True) and scheduler:
            next_dt = scheduler.get_next_run(s["id"])
        if next_dt is not None:
            if next_dt.tzinfo is None:
                next_dt = next_dt.replace(tzinfo=timezone.utc)
            s["next_run"] = next_dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        else:
            s["next_run"] = None
    return success_response(data={"schedules": schedules})


@schedules_bp.route("/api/schedules", methods=["POST"])
@require_role("operator")
def create_schedule():
    db = resolve_runtime_dep("db")
    scheduler = resolve_runtime_dep("scheduler")
    source_manager = resolve_runtime_dep("source_manager")
    make_unavailable = resolve_main_attr("_make_unavailable_response")
    make_error = resolve_main_attr("_make_error_response")
    validate_smb_path = resolve_main_attr("validate_smb_path")
    log_success = resolve_main_attr("log_success")
    log_error = resolve_main_attr("log_error")

    try:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return error_response(
                message="Request body must be a JSON object",
                code="invalid_request",
                status_code=400,
            )

        ok, reason = validate_data_tape_eligibility(data.get("tapes", []), db, "schedule")
        if not ok:
            return error_response(message=reason, status_code=400)
        valid, error = validate_job_name(data.get("name"))
        if not valid:
            return jsonify({"success": False, "error": error}), 400
        source_id = str(data.get("source_id") or "").strip()
        if not source_id:
            return jsonify({"success": False, "error": "source_id is required"}), 400
        if source_manager is None:
            if make_unavailable is not None:
                return make_unavailable(
                    "sources_unavailable",
                    "Source store not initialized",
                    resolve_runtime_dep("source_manager_unavailable_reason"),
                    503,
                )
            return error_response(message="Source store not initialized", code="sources_unavailable", status_code=503)
        source = source_manager.get_source(source_id, include_password=False)
        if not source:
            return jsonify({"success": False, "error": f"Source '{source_id}' not found"}), 400
        source_type = (source.get("source_type") or "smb").strip().lower()
        source_path = source.get("source_path") or ""
        source_err = _validate_schedule_source(source, make_error, validate_smb_path)
        if source_err is not None:
            return source_err

        cron_expr = data.get("cron", "")
        cron_validator = scheduler.validate_cron_expression if scheduler else BackupScheduler.validate_cron_expression
        valid, error = cron_validator(cron_expr)
        if not valid:
            return error_response(message=error, code="invalid_cron", status_code=400)

        drive, drive_err = _validate_schedule_drive(data.get("drive", 0), db)
        if drive_err is not None:
            return drive_err

        backup_mode = data.get("backup_mode", "full")
        raw_job_type_val = data.get("job_type")
        if raw_job_type_val is not None and not isinstance(raw_job_type_val, str):
            return error_response(message="job_type must be a string", code="invalid_job_type", status_code=400)
        raw_job_type = (raw_job_type_val or "backup").strip().lower()
        if raw_job_type not in ("backup", "archive"):
            return error_response(message=f"Unsupported schedule job_type '{raw_job_type}'", code="invalid_job_type", status_code=400)

        from backend.archival_policy import resolve_job_archival_policy

        requested_policy = data.get("archival_policy")
        if raw_job_type == "archive" and requested_policy is None:
            requested_policy = "delete_source"
        confirm_delete = data.get("confirm_archive_delete") is True
        try:
            archival_policy = resolve_job_archival_policy(
                raw_job_type,
                requested_policy,
                verify_enabled=True,
                confirm_archive_delete=confirm_delete,
                require_confirmation=(raw_job_type == "archive"),
            )
        except ValueError as policy_err:
            return error_response(message=str(policy_err), code="invalid_archival_policy", status_code=400)

        compression = data.get("compression")
        if not compression:
            compression = "zstd" if data.get("compress") else "none"

        from backend.utils.bandwidth import validate_bandwidth_limit_mibps
        try:
            bandwidth_limit_mibps = validate_bandwidth_limit_mibps(data.get("bandwidth_limit_mibps"))
        except ValueError as bw_err:
            return error_response(message=str(bw_err), code="invalid_bandwidth_limit", status_code=400)

        default_verify = db.get_bool_setting("verification_enabled", True) if hasattr(db, "get_bool_setting") else True
        schedule_id = db.create_schedule(
            name=data["name"],
            source_id=source_id,
            cron=cron_expr,
            tapes=data.get("tapes", []),
            verify=True if archival_policy == "delete_source" else default_verify,
            duplicate=data.get("duplicate", False),
            compression=compression,
            enabled=data.get("enabled", True),
            source_config={"source_id": source_id, "source_path": source_path, "source_type": source_type},
            drive=drive,
            backup_mode=backup_mode,
            job_type=raw_job_type,
            archival_policy=archival_policy,
            confirm_archive_delete=confirm_delete and archival_policy == "delete_source",
            bandwidth_limit_mibps=bandwidth_limit_mibps,
        )
        if scheduler:
            scheduler.reload_schedules()
        if log_success:
            log_success(f"Created schedule #{schedule_id}: {data['name']}", "schedule")
        return success_response(data={"schedule_id": schedule_id}, status_code=201)
    except Exception as e:
        if log_error:
            log_error(f"Failed to create schedule: {e}", "schedule")
        return error_response(message=str(e))


@schedules_bp.route("/api/schedules/<int:schedule_id>/toggle", methods=["POST"])
@require_role("operator")
def toggle_schedule(schedule_id):
    db = resolve_runtime_dep("db")
    scheduler = resolve_runtime_dep("scheduler")
    try:
        schedule = db.get_schedule(schedule_id)
        if schedule and not schedule.get("enabled"):
            ok, reason = validate_data_tape_eligibility(schedule.get("tapes", []), db, "schedule")
            if not ok:
                return error_response(message=reason, status_code=400)
        db.toggle_schedule(schedule_id)
        if scheduler:
            scheduler.reload_schedules()
        return success_response(message="Schedule toggled")
    except Exception as e:
        return error_response(message=str(e))


@schedules_bp.route("/api/schedules/<int:schedule_id>", methods=["DELETE"])
@require_role("operator")
def delete_schedule(schedule_id):
    db = resolve_runtime_dep("db")
    scheduler = resolve_runtime_dep("scheduler")
    log_success = resolve_main_attr("log_success")
    log_error = resolve_main_attr("log_error")
    try:
        db.delete_schedule(schedule_id)
        if scheduler:
            scheduler.reload_schedules()
        if log_success:
            log_success(f"Deleted schedule #{schedule_id}", "schedule")
        return success_response(message="Schedule deleted")
    except Exception as e:
        if log_error:
            log_error(f"Failed to delete schedule #{schedule_id}: {e}", "schedule")
        return error_response(message=str(e))


@schedules_bp.route("/api/schedules/<int:schedule_id>", methods=["PUT", "PATCH"])
@require_role("operator")
def update_schedule_route(schedule_id):
    db = resolve_runtime_dep("db")
    scheduler = resolve_runtime_dep("scheduler")
    source_manager = resolve_runtime_dep("source_manager")
    make_error = resolve_main_attr("_make_error_response")
    log_success = resolve_main_attr("log_success")
    log_error = resolve_main_attr("log_error")
    try:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return error_response(
                message="Request body must be a JSON object",
                code="invalid_request",
                status_code=400,
            )

        updates: Dict[str, Any] = {}
        if "name" in data:
            valid, error = validate_job_name(data["name"])
            if not valid:
                return jsonify({"success": False, "error": error}), 400
            updates["name"] = data["name"]

        if "cron" in data:
            cron_validator = scheduler.validate_cron_expression if scheduler else BackupScheduler.validate_cron_expression
            valid, error = cron_validator(data["cron"])
            if not valid:
                return error_response(message=error, code="invalid_cron", status_code=400)
            updates["cron"] = data["cron"]

        if "source_id" in data:
            if source_manager is None:
                return error_response(
                    message="Source store not initialized",
                    code="sources_unavailable",
                    status_code=503,
                )
            source_id = str(data["source_id"] or "").strip()
            source = source_manager.get_source(source_id, include_password=False)
            if not source:
                return jsonify({"success": False, "error": f"Source '{source_id}' not found"}), 400
            validate_smb_path = resolve_main_attr("validate_smb_path")
            source_err = _validate_schedule_source(source, make_error, validate_smb_path)
            if source_err is not None:
                return source_err
            source_type = (source.get("source_type") or "smb").strip().lower()
            updates["source_id"] = source_id
            updates["source_config"] = {
                "source_id": source_id,
                "source_path": source.get("source_path", ""),
                "source_type": source_type,
            }

        if "drive" in data:
            drive, drive_err = _validate_schedule_drive(data["drive"], db)
            if drive_err is not None:
                return drive_err
            updates["drive"] = drive

        existing_schedule = db.get_schedule(schedule_id)
        if not existing_schedule:
            return error_response(message="Schedule not found", status_code=404)

        if "tapes" in data or data.get("enabled"):
            ok, reason = validate_data_tape_eligibility(
                data.get("tapes", existing_schedule.get("tapes", [])), db, "schedule"
            )
            if not ok:
                return error_response(message=reason, status_code=400)

        if "job_type" in data:
            if data["job_type"] is not None and not isinstance(data["job_type"], str):
                return error_response(message="job_type must be a string", code="invalid_job_type", status_code=400)
            jt = str(data["job_type"] or "backup").strip().lower()
            if jt not in ("backup", "archive"):
                return error_response(message=f"Unsupported schedule job_type '{jt}'", code="invalid_job_type", status_code=400)
            updates["job_type"] = jt
            updates["schedule_type"] = jt

        target_job_type = updates.get("job_type") or existing_schedule.get("job_type") or "backup"
        source_changed = "source_id" in updates and str(updates["source_id"]) != str(existing_schedule.get("source_id") or "")
        switched_to_archive = target_job_type == "archive" and (existing_schedule.get("job_type") or "backup") != "archive"

        from backend.archival_policy import resolve_job_archival_policy

        if target_job_type == "archive":
            req_policy = data.get("archival_policy")
            if req_policy is None:
                req_policy = "delete_source"
            needs_reconfirm = switched_to_archive or source_changed or ("archival_policy" in data) or ("job_type" in data)
            confirm_flag = data.get("confirm_archive_delete") is True
            if not needs_reconfirm and existing_schedule.get("confirm_archive_delete"):
                confirm_flag = True
            try:
                resolved_policy = resolve_job_archival_policy(
                    "archive",
                    req_policy,
                    verify_enabled=True,
                    confirm_archive_delete=confirm_flag,
                    require_confirmation=True,
                )
            except ValueError as policy_err:
                return error_response(message=str(policy_err), code="confirmation_required", status_code=400)
            updates["archival_policy"] = resolved_policy
            updates["confirm_archive_delete"] = resolved_policy == "delete_source" and confirm_flag
            if resolved_policy == "delete_source":
                updates["verify"] = True
        else:
            try:
                resolve_job_archival_policy("backup", data.get("archival_policy"))
            except ValueError as policy_err:
                return error_response(message=str(policy_err), code="invalid_archival_policy", status_code=400)
            updates["archival_policy"] = "none"
            updates["confirm_archive_delete"] = False

        for field in ("tapes", "verify", "duplicate", "backup_mode", "enabled"):
            if field in data:
                if field == "verify" and updates.get("archival_policy") == "delete_source":
                    updates["verify"] = True
                else:
                    updates[field] = data[field]

        if "compression" in data:
            comp = data["compression"]
            if isinstance(comp, bool):
                updates["compression"] = "zstd" if comp else "none"
            else:
                updates["compression"] = comp

        if "compression" not in updates and "compress" in data:
            updates["compression"] = "zstd" if data["compress"] else "none"

        if "bandwidth_limit_mibps" in data:
            from backend.utils.bandwidth import validate_bandwidth_limit_mibps
            try:
                updates["bandwidth_limit_mibps"] = validate_bandwidth_limit_mibps(data.get("bandwidth_limit_mibps"))
            except ValueError as bw_err:
                return error_response(message=str(bw_err), code="invalid_bandwidth_limit", status_code=400)

        if db.update_schedule(schedule_id, **updates):
            if scheduler:
                scheduler.reload_schedules()
            if log_success:
                log_success(f"Updated schedule #{schedule_id}", "schedule")
            return success_response(message="Schedule updated")
        else:
            schedule = db.get_schedule(schedule_id)
            if schedule:
                return success_response(message="No changes made")
            return error_response(message="Schedule not found", status_code=404)
    except Exception as e:
        if log_error:
            log_error(f"Failed to update schedule #{schedule_id}: {e}", "schedule")
        return error_response(message=str(e))
