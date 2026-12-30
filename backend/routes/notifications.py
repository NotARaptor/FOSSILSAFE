import json

from flask import Blueprint, current_app, jsonify, request

from backend.auth import require_admin
from backend.routes._deps import resolve_main_attr, resolve_runtime_dep

notifications_bp = Blueprint("notifications", __name__)


@notifications_bp.route("/api/notifications/settings")
@require_admin
def get_notification_settings():
    """Get notification configuration (secrets masked)."""
    db = resolve_runtime_dep("db")
    make_error = resolve_main_attr("_make_error_response")
    mask_config = resolve_main_attr("_mask_notifications_config")
    try:
        if not db:
            return make_error("db_unavailable", "Database unavailable", 503)
        notifications = db.get_setting("notifications", {}) or {}
        return jsonify({"success": True, "settings": mask_config(notifications)})
    except Exception as e:
        current_app.logger.exception("Failed to get notification settings")
        return make_error("settings_error", str(e), 500)


@notifications_bp.route("/api/notifications/settings", methods=["POST"])
@require_admin
def update_notification_settings():
    """Update notification configuration (encrypting SMTP password at rest)."""
    db = resolve_runtime_dep("db")
    make_error = resolve_main_attr("_make_error_response")
    decrypt_config = resolve_main_attr("_decrypt_notifications_config")
    log_info = resolve_main_attr("log_info")
    try:
        if not db:
            return make_error("db_unavailable", "Database unavailable", 503)
        payload = request.get_json()
        if not payload:
            return make_error("invalid_request", "Request body is required", 400)

        from backend.utils.encryption import encrypt_secret

        existing = db.get_setting("notifications", {}) or {}
        to_store = json.loads(json.dumps(payload))
        smtp_new = to_store.get("smtp")
        if isinstance(smtp_new, dict):
            pw = smtp_new.get("password")
            if pw in (None, "", "***REDACTED***"):
                existing_pw = (existing.get("smtp") or {}).get("password")
                if existing_pw:
                    smtp_new["password"] = existing_pw
            else:
                smtp_new["password"] = encrypt_secret(str(pw))

        db.set_setting("notifications", to_store)

        from backend.notifications.manager import notification_manager

        notification_manager.load_config(decrypt_config(to_store))

        log_info("Notification settings updated", "system")
        return jsonify({"success": True})
    except Exception as e:
        current_app.logger.exception("Failed to update notification settings")
        return make_error("settings_error", str(e), 500)


@notifications_bp.route("/api/notifications/test", methods=["POST"])
@require_admin
def test_notification():
    """Test notification delivery."""
    db = resolve_runtime_dep("db")
    make_error = resolve_main_attr("_make_error_response")
    decrypt_config = resolve_main_attr("_decrypt_notifications_config")
    try:
        if not db:
            return make_error("db_unavailable", "Database unavailable", 503)
        payload = request.get_json()
        if not payload:
            return make_error("invalid_request", "Request body is required", 400)

        provider_type = payload.get("provider")
        if not provider_type:
            return make_error("invalid_request", "Provider type is required", 400)

        notifications = db.get_setting("notifications", {}) or {}
        from backend.notifications.manager import notification_manager

        notification_manager.load_config(decrypt_config(notifications))

        success, message = notification_manager.test_provider(provider_type)

        if success:
            return jsonify({"success": True, "message": message})
        else:
            return make_error("test_failed", message, 400)
    except Exception as e:
        current_app.logger.exception("Failed to test notification")
        return make_error("test_error", str(e), 500)
