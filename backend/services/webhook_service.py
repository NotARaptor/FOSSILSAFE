import json
import threading
import hmac
import hashlib
import requests
import logging
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

class WebhookService:
    """Service for managing and dispatching asynchronous webhooks."""
    
    _instance = None
    _lock = threading.Lock()
    
    def __new__(cls, db=None):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance
    
    def __init__(self, db=None):
        if db is not None or not self._initialized:
            self.db = db
        if self._initialized:
            return
        self._initialized = True
        logger.info("WebhookService initialized")

    def trigger_event(self, event_type: str, payload: Dict[str, Any]):
        """Trigger a webhook and notification event asynchronously."""
        thread = threading.Thread(target=self._dispatch_event, args=(event_type, payload))
        thread.daemon = True
        thread.start()

    @staticmethod
    def _normalize_notification_event(event_type: str) -> str:
        mapping = {
            'JOB_START': 'job_started',
            'JOB_STARTED': 'job_started',
            'JOB_COMPLETED': 'job_completed',
            'JOB_FAILED': 'job_failed',
            'TAPE_CHANGE_REQUIRED': 'tape_needed',
            'TAPE_NEEDED': 'tape_needed',
            'RESTORE_COMPLETED': 'restore_completed',
            'RESTORE_FAILED': 'restore_failed',
        }
        return mapping.get((event_type or '').upper(), (event_type or '').lower())

    def _dispatch_event(self, event_type: str, payload: Dict[str, Any]):
        """Internal dispatcher that runs in a background thread."""
        try:
            try:
                from backend.notifications.manager import notification_manager
                if notification_manager.providers:
                    norm_event = self._normalize_notification_event(event_type)
                    notification_manager.send_notification(norm_event, dict(payload or {}))
            except Exception as notif_err:
                logger.warning(f"Notification dispatch error: {notif_err}")

            if not self.db:
                return
            webhooks = self.db.get_webhooks(active_only=True)
            if not webhooks:
                return

            # Enrich payload
            enriched_payload = {
                "event": event_type,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "data": payload,
                "source": "FossilSafe"
            }
            payload_bytes = json.dumps(enriched_payload, sort_keys=True).encode('utf-8')

            for webhook in webhooks:
                # Filter by event type if restricted
                allowed_events = webhook.get('event_types', [])
                if allowed_events and event_type not in allowed_events:
                    continue

                self._send_to_webhook(webhook, payload_bytes)

        except Exception as e:
            logger.error(f"Webhook dispatch error: {e}")

    def _send_to_webhook(self, webhook: Dict[str, Any], payload_bytes: bytes):
        """Send the payload to a specific webhook endpoint."""
        from backend.utils.validation import validate_webhook_url

        url = webhook.get('url')
        secret = webhook.get('secret')
        valid_url, url_err = validate_webhook_url(url)
        if not valid_url:
            logger.warning(f"Blocked webhook delivery to {url}: {url_err}")
            return
        
        headers = {
            'Content-Type': 'application/json',
            'User-Agent': 'FossilSafe-Webhook-Service/1.0',
            'X-FossilSafe-Event': 'true'
        }

        # Add HMAC signature if secret is provided (decrypt transparently, allowing legacy plaintext)
        if secret:
            from backend.utils.encryption import decrypt_secret
            try:
                plain_secret = decrypt_secret(secret) or secret
            except Exception:
                plain_secret = secret
            signature = hmac.new(plain_secret.encode(), payload_bytes, hashlib.sha256).hexdigest()
            headers['X-FossilSafe-Signature'] = f"sha256={signature}"

        try:
            response = requests.post(url, data=payload_bytes, headers=headers, timeout=10, allow_redirects=False)
            if 300 <= response.status_code < 400:
                logger.warning(f"Blocked webhook redirect for {url}: Status {response.status_code}")
            elif response.status_code >= 400:
                logger.warning(f"Webhook delivery failed for {url}: Status {response.status_code}")
            else:
                logger.debug(f"Webhook delivered to {url}")
        except Exception as e:
            logger.error(f"Failed to deliver webhook to {url}: {e}")

# Global instance initialization helper
def init_webhook_service(db):
    return WebhookService(db)
