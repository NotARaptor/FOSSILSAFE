from flask import Blueprint, current_app, jsonify, request

from backend.auth import require_role
from backend.routes._deps import resolve_main_attr
from backend.utils.responses import error_response

external_media_bp = Blueprint("external_media", __name__)


def _make_err(code: str, message: str, status_code: int):
    make_error = resolve_main_attr("_make_error_response")
    if make_error is not None:
        return make_error(code, message, status_code)
    return error_response(message=message, code=code, status_code=status_code)


@external_media_bp.route("/api/external-media")
@require_role("viewer")
def list_external_media():
    """List all detected external/removable drives."""
    make_error = resolve_main_attr("_make_error_response")
    try:
        from backend.utils.external_media import list_external_drives

        drives = list_external_drives()
        return jsonify({"success": True, "drives": drives})
    except Exception as e:
        current_app.logger.exception("Failed to list external media")
        return make_error("external_media_error", str(e), 500)


@external_media_bp.route("/api/external-media/<path:device>/info")
@require_role("viewer")
def get_external_media_info(device):
    """Get detailed information about a specific external drive."""
    make_error = resolve_main_attr("_make_error_response")
    try:
        from backend.utils.external_media import get_drive_info

        if not device.startswith("/dev/"):
            device = f"/dev/{device}"

        info = get_drive_info(device)
        if not info:
            return make_error("not_found", "Drive not found", 404)

        return jsonify({"success": True, "drive": info})
    except Exception as e:
        current_app.logger.exception("Failed to get drive info")
        return make_error("external_media_error", str(e), 500)


@external_media_bp.route("/api/external-media/<path:device>/mount", methods=["POST"])
@require_role("operator")
def mount_external_media(device):
    """Mount an external drive."""
    make_error = resolve_main_attr("_make_error_response")
    log_info = resolve_main_attr("log_info")
    try:
        from backend.utils.external_media import mount_drive

        if not device.startswith("/dev/"):
            device = f"/dev/{device}"

        payload = request.get_json(silent=True)
        if payload is None:
            if request.get_data(cache=True).strip():
                return _make_err("invalid_request", "Request body must be a JSON object", 400)
            payload = {}
        elif not isinstance(payload, dict):
            return _make_err("invalid_request", "Request body must be a JSON object", 400)

        mount_point = payload.get("mount_point")
        if mount_point is not None and (not isinstance(mount_point, str) or not mount_point.strip()):
            return _make_err("invalid_request", "mount_point must be a non-empty string", 400)

        success, result = mount_drive(device, mount_point)
        if success:
            if log_info:
                log_info(f"Mounted external drive {device} at {result}", "system")
            return jsonify({"success": True, "mount_point": result})
        else:
            return _make_err("mount_failed", result, 400)
    except Exception as e:
        current_app.logger.exception("Failed to mount drive")
        return make_error("external_media_error", str(e), 500)


@external_media_bp.route("/api/external-media/<path:device>/unmount", methods=["POST"])
@require_role("operator")
def unmount_external_media(device):
    """Unmount an external drive."""
    make_error = resolve_main_attr("_make_error_response")
    log_info = resolve_main_attr("log_info")
    try:
        from backend.utils.external_media import is_safe_to_unmount, unmount_drive

        if not device.startswith("/dev/"):
            device = f"/dev/{device}"

        is_safe, reason = is_safe_to_unmount(device)
        if not is_safe:
            return make_error("unsafe_unmount", reason, 400)

        success, result = unmount_drive(device)
        if success:
            log_info(f"Unmounted external drive {device}", "system")
            return jsonify({"success": True, "message": result})
        else:
            return make_error("unmount_failed", result, 400)
    except Exception as e:
        current_app.logger.exception("Failed to unmount drive")
        return make_error("external_media_error", str(e), 500)
