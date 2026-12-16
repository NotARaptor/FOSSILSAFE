import logging
from typing import Dict, List
from backend.database import Database
from backend.utils.datetime import now_utc_iso

logger = logging.getLogger(__name__)


def is_legacy_header_parser_artifact(alert: Dict) -> bool:
    """Return True if a stored row matches the historical [0x2e] page-header bug."""
    try:
        code = int(alert.get('alert_code') or alert.get('code') or 0)
    except (TypeError, ValueError):
        code = 0
    name = str(alert.get('alert_name') or alert.get('name') or '').strip()
    return code == 46 and name == 'Unknown Alert (46)'


def _dedup_bucket_key(alert: Dict) -> tuple:
    created = str(alert.get('created_at') or '')
    hour_bucket = created[:13] if len(created) >= 13 else created
    code = str(alert.get('alert_code') or alert.get('code') or '')
    name = str(alert.get('alert_name') or alert.get('name') or '').strip().lower()
    severity = str(alert.get('severity') or 'info').lower()
    return (code, name, severity, hour_bucket)


class HealthService:
    """Service for calculating predictive health scores for appliance hardware."""

    def __init__(self, db: Database):
        self.db = db
        self.weights = {
            'critical': 25,
            'warning': 10,
            'info': 2,
        }

    def calculate_drive_health_score(self, drive_id: str, days: int = 30) -> Dict:
        """
        Calculate a predictive health score (0-100) from valid 30-day TapeAlerts.

        Historical `[0x2e]` header parser artifacts are preserved in storage for auditability
        but excluded from health deductions, and repeated identical events in the same hour
        are collapsed into a single incident for scoring stability.
        """
        try:
            alerts = self.db.get_drive_alert_history(drive_id, days=days)

            base_score = 100.0
            deductions = 0.0
            stats = {
                'critical': 0,
                'warning': 0,
                'info': 0,
                'total': 0,
                'raw_total': len(alerts),
                'unique_incidents': 0,
                'parser_artifacts': 0,
            }
            seen_incidents = set()
            observed_codes = set()
            cleaning_alerts = 0

            for alert in alerts:
                if is_legacy_header_parser_artifact(alert):
                    stats['parser_artifacts'] += 1
                    continue

                severity = str(alert.get('severity') or 'info').lower()
                if severity not in ('critical', 'warning', 'info'):
                    severity = 'info'

                bucket = _dedup_bucket_key(alert)
                if bucket in seen_incidents:
                    continue
                seen_incidents.add(bucket)

                stats[severity] += 1
                stats['total'] += 1
                stats['unique_incidents'] += 1

                code = alert.get('alert_code') or alert.get('code')
                if code is not None:
                    observed_codes.add(int(code))
                    if int(code) in (20, 21, 22, 23):
                        cleaning_alerts += 1

                deductions += self.weights.get(severity, self.weights['info'])

            final_score = max(0.0, base_score - deductions)

            status = 'healthy'
            if final_score < 50:
                status = 'critical'
            elif final_score < 85:
                status = 'degraded'

            recommendations: List[str] = []
            if stats['critical'] > 0:
                recommendations.append('Critical TapeAlerts recorded: inspect drive hardware, SAS cabling, and recent media before further writes.')
            if cleaning_alerts > 0:
                recommendations.append('Cleaning TapeAlerts reported: run a drive clean cycle using a valid LTO cleaning cartridge.')
            if stats['warning'] > 0 and stats['critical'] == 0:
                recommendations.append('Warning TapeAlerts detected: monitor error rates and inspect suspect cartridges.')
            if stats['total'] == 0 and stats['parser_artifacts'] > 0:
                recommendations.append('No active TapeAlerts; legacy 0x2e header parser records were filtered from scoring.')
            if not recommendations:
                recommendations.append('Drive telemetry nominal.')

            return {
                'drive_id': drive_id,
                'score': round(final_score, 1),
                'status': status,
                'alert_stats': stats,
                'recommendations': recommendations,
                'period_days': days,
                'updated_at': now_utc_iso(),
            }

        except Exception as e:
            logger.error(f"Failed to calculate drive health for {drive_id}: {e}")
            return {
                'drive_id': drive_id,
                'score': 0,
                'status': 'unknown',
                'alert_stats': {'critical': 0, 'warning': 0, 'info': 0, 'total': 0, 'raw_total': 0, 'unique_incidents': 0, 'parser_artifacts': 0},
                'recommendations': ['Telemetry unavailable: inspect backend database or hardware controller.'],
                'period_days': days,
                'updated_at': now_utc_iso(),
                'error': str(e),
            }

    def get_all_drives_health(self, drive_ids: List[str]) -> List[Dict]:
        """Get health scores for a list of drives."""
        return [self.calculate_drive_health_score(d) for d in drive_ids]
