"""SSRF-validated webhook notification providers for PagerDuty, Teams, Gotify, and ntfy."""
import json
import logging
import urllib.request
from typing import Any, Dict, Optional, Tuple

from backend.notifications.base import NotificationProvider
from backend.notifications.webhook_notifier import _NoRedirectHandler
from backend.utils.validation import validate_webhook_url

logger = logging.getLogger(__name__)


def _post_json(url: str, payload: Dict[str, Any], headers: Optional[Dict[str, str]] = None, timeout: int = 10) -> Tuple[bool, Optional[str]]:
    valid, err = validate_webhook_url(url)
    if not valid:
        return False, err or "Blocked webhook URL"
    req_headers = {"Content-Type": "application/json", "User-Agent": "FossilSafe/1.1"}
    if headers:
        req_headers.update(headers)
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    opener = urllib.request.build_opener(_NoRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            if 200 <= resp.status < 300:
                return True, None
            return False, f"HTTP {resp.status}"
    except Exception as exc:
        logger.warning("Notification POST failed for %s: %s", url, exc)
        return False, str(exc)


class PagerDutyNotifier(NotificationProvider):
    """PagerDuty Events v2 notifier."""

    DEFAULT_URL = "https://events.pagerduty.com/v2/enqueue"

    def send(self, event_type: str, data: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        if not self.enabled:
            return True, None
        routing_key = str(self.config.get("routing_key") or "").strip()
        if not routing_key:
            return False, "PagerDuty routing_key is required"
        url = str(self.config.get("url") or self.DEFAULT_URL).strip()
        severity = str(data.get("severity") or ("error" if "fail" in event_type else "info")).lower()
        if severity not in ("critical", "error", "warning", "info"):
            severity = "info"
        payload = {
            "routing_key": routing_key,
            "event_action": "trigger",
            "payload": {
                "summary": str(data.get("message") or event_type)[:1024],
                "source": str(data.get("source") or "fossilsafe"),
                "severity": severity,
                "custom_details": data,
            },
        }
        return _post_json(url, payload)

    def test_connection(self) -> Tuple[bool, str]:
        ok, err = self.send("test", {"severity": "info", "message": "FossilSafe PagerDuty test"})
        return (True, "PagerDuty notification sent") if ok else (False, err or "PagerDuty failed")


class TeamsNotifier(NotificationProvider):
    """Microsoft Teams incoming webhook notifier."""

    def send(self, event_type: str, data: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        if not self.enabled:
            return True, None
        url = str(self.config.get("url") or "").strip()
        if not url:
            return False, "Teams webhook URL is required"
        payload = {
            "title": f"FossilSafe: {event_type}",
            "text": str(data.get("message") or json.dumps(data)),
        }
        return _post_json(url, payload)

    def test_connection(self) -> Tuple[bool, str]:
        ok, err = self.send("test", {"severity": "info", "message": "FossilSafe Teams test"})
        return (True, "Teams notification sent") if ok else (False, err or "Teams failed")


class GotifyNotifier(NotificationProvider):
    """Gotify push notification provider."""

    def send(self, event_type: str, data: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        if not self.enabled:
            return True, None
        base_url = str(self.config.get("url") or "").strip().rstrip("/")
        token = str(self.config.get("token") or "").strip()
        if not base_url or not token:
            return False, "Gotify url and token are required"
        priority_map = {"critical": 9, "error": 8, "warning": 5, "info": 3}
        sev = str(data.get("severity") or "info").lower()
        payload = {
            "title": f"FossilSafe: {event_type}",
            "message": str(data.get("message") or event_type),
            "priority": priority_map.get(sev, 3),
        }
        return _post_json(f"{base_url}/message", payload, headers={"X-Gotify-Key": token})

    def test_connection(self) -> Tuple[bool, str]:
        ok, err = self.send("test", {"severity": "info", "message": "FossilSafe Gotify test"})
        return (True, "Gotify notification sent") if ok else (False, err or "Gotify failed")


class NtfyNotifier(NotificationProvider):
    """ntfy push notification provider."""

    def send(self, event_type: str, data: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        if not self.enabled:
            return True, None
        url = str(self.config.get("url") or "").strip().rstrip("/")
        topic = str(self.config.get("topic") or "").strip()
        if not url or not topic:
            return False, "ntfy url and topic are required"
        headers = {}
        token = str(self.config.get("token") or "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        payload = {
            "topic": topic,
            "title": f"FossilSafe: {event_type}",
            "message": str(data.get("message") or event_type),
        }
        return _post_json(url, payload, headers=headers)

    def test_connection(self) -> Tuple[bool, str]:
        ok, err = self.send("test", {"severity": "info", "message": "FossilSafe ntfy test"})
        return (True, "ntfy notification sent") if ok else (False, err or "ntfy failed")
