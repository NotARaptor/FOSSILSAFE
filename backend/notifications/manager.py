"""
Notification manager to coordinate notification providers.
"""
import logging
import threading
from typing import Dict, Any, List, Tuple
from backend.notifications.base import NotificationProvider
from backend.notifications.smtp_notifier import SMTPNotifier
from backend.notifications.webhook_notifier import WebhookNotifier
from backend.notifications.snmp_notifier import SnmpNotifier
from backend.notifications.extra_notifiers import (
    GotifyNotifier,
    NtfyNotifier,
    PagerDutyNotifier,
    TeamsNotifier,
)
from backend.notifications.syslog_forwarder import SyslogForwarder

logger = logging.getLogger(__name__)

_PROVIDER_CLASSES = {
    'smtp': SMTPNotifier,
    'webhook': WebhookNotifier,
    'snmp': SnmpNotifier,
    'pagerduty': PagerDutyNotifier,
    'teams': TeamsNotifier,
    'gotify': GotifyNotifier,
    'ntfy': NtfyNotifier,
    'syslog': SyslogForwarder,
}

_SEVERITY_RANK = {'debug': 0, 'info': 1, 'notice': 2, 'warning': 3, 'error': 4, 'critical': 5}


def build_weekly_digest(db) -> Dict[str, Any]:
    """Summarize last 7 days of jobs, verification reports, tape alerts, and low cleaners."""
    from datetime import datetime, timedelta, timezone
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    jobs_summary = {'completed': 0, 'failed': 0, 'warning': 0, 'total': 0}
    try:
        rows = db.execute("SELECT status, COUNT(*) as cnt FROM jobs WHERE created_at >= ? GROUP BY status", (cutoff,)).fetchall()
        for r in rows:
            st = (r['status'] or '').lower()
            jobs_summary['total'] += int(r['cnt'])
            if st in jobs_summary:
                jobs_summary[st] += int(r['cnt'])
    except Exception:
        pass

    alert_count = 0
    try:
        row = db.execute("SELECT COUNT(*) as cnt FROM tape_alerts WHERE created_at >= ?", (cutoff,)).fetchone()
        alert_count = int(row['cnt']) if row else 0
    except Exception:
        pass

    low_cleaners = []
    try:
        rows = db.execute(
            "SELECT barcode, cleaning_remaining_uses FROM tapes WHERE is_cleaning_tape = 1 AND cleaning_remaining_uses IS NOT NULL AND cleaning_remaining_uses <= 5"
        ).fetchall()
        low_cleaners = [{'barcode': r['barcode'], 'remaining': r['cleaning_remaining_uses']} for r in rows]
    except Exception:
        pass

    return {
        'period_days': 7,
        'generated_at': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
        'jobs': jobs_summary,
        'tape_alerts': alert_count,
        'low_cleaning_cartridges': low_cleaners,
        'message': (
            f"Weekly Digest: {jobs_summary['completed']} completed, {jobs_summary['failed']} failed, "
            f"{alert_count} tape alert(s), {len(low_cleaners)} low cleaning cartridge(s)."
        ),
        'severity': 'warning' if (jobs_summary['failed'] or low_cleaners) else 'info',
    }


class NotificationManager:
    """Singleton manager for notification providers."""
    
    _instance = None
    _lock = threading.Lock()
    
    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance
    
    def __init__(self):
        if self._initialized:
            return
        
        self.providers: List[NotificationProvider] = []
        self._provider_keys: Dict[int, str] = {}
        self.routing_rules: Dict[str, Dict[str, Any]] = {}
        self.config: Dict[str, Any] = {}
        self._initialized = True
    
    def load_config(self, config: Dict[str, Any]):
        """Load notification configuration, routing rules, and initialize providers."""
        self.config = config
        self.providers = []
        self._provider_keys = {}
        self.routing_rules = config.get('routing_rules') or {}
        
        # Initialize providers with per-provider fault isolation
        for key, provider_cls in _PROVIDER_CLASSES.items():
            provider_cfg = config.get(key, {})
            if isinstance(provider_cfg, dict) and provider_cfg.get('enabled'):
                try:
                    inst = provider_cls(provider_cfg)
                    self.providers.append(inst)
                    self._provider_keys[id(inst)] = key
                except Exception as exc:
                    logger.warning(f"Failed to initialize {key} notification provider: {exc}")

    def _matches_routing(self, provider_key: str, event_type: str, data: Dict[str, Any]) -> bool:
        rule = self.routing_rules.get(provider_key)
        if not isinstance(rule, dict):
            return True
        allowed_events = rule.get('events')
        if isinstance(allowed_events, list) and allowed_events and event_type not in allowed_events and '*' not in allowed_events:
            return False
        min_sev = str(rule.get('min_severity') or '').strip().lower()
        if min_sev and min_sev in _SEVERITY_RANK:
            ev_sev = str((data or {}).get('severity') or ('error' if 'fail' in event_type or 'error' in event_type else 'info')).lower()
            if _SEVERITY_RANK.get(ev_sev, 1) < _SEVERITY_RANK[min_sev]:
                return False
        return True
    
    def send_notification(self, event_type: str, data: Dict[str, Any]) -> List[Tuple[str, bool, str]]:
        """Send notification to all enabled providers matching configured routing rules."""
        results = []
        
        for provider in self.providers:
            if not provider.is_enabled():
                continue
            pkey = self._provider_keys.get(id(provider), '')
            if pkey and not self._matches_routing(pkey, event_type, data):
                continue
            
            provider_name = provider.__class__.__name__
            success, error = provider.send(event_type, data)
            results.append((provider_name, success, error or ''))
        
        return results
    
    def test_provider(self, provider_type: str) -> Tuple[bool, str]:
        """Test a specific provider."""
        provider_cls = _PROVIDER_CLASSES.get(provider_type)
        if not provider_cls:
            return False, f"Unknown provider type: {provider_type}"
        provider_cfg = self.config.get(provider_type, {})
        if not provider_cfg:
            return False, f"{provider_type} not configured"
        provider = provider_cls(provider_cfg)
        return provider.test_connection()
    
    def get_enabled_providers(self) -> List[str]:
        """Get list of enabled provider names."""
        return [p.__class__.__name__ for p in self.providers if p.is_enabled()]


# Global instance
notification_manager = NotificationManager()
