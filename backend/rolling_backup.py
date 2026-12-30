#!/usr/bin/env python3
"""
Rolling Backup Engine (GFS-style retention policy classification and enforcement).

Classifies backup sets and cartridges into daily/weekly/monthly/archive pools,
computes expiration dates, protects WORM-locked tapes and full bases with active
incremental dependents, and transitions eligible expired tapes non-destructively
to ``reclaimable`` status when ``apply=True``.
"""
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Set


def _parse_dt(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def classify_gfs_pool(created_at: Optional[datetime], explicit_pool: Optional[str] = None) -> str:
    """Classify a backup/tape into a GFS pool deterministically."""
    if explicit_pool and explicit_pool.lower() in ("daily", "weekly", "monthly", "archive"):
        return explicit_pool.lower()
    if created_at is None:
        return "daily"
    if created_at.day == 1:
        return "monthly"
    if created_at.weekday() == 6:  # Sunday
        return "weekly"
    return "daily"


class RollingBackupEngine:
    def __init__(self, db, backup_engine=None):
        self.db = db
        self.backup_engine = backup_engine

    def _retention_days(self) -> Dict[str, Optional[int]]:
        daily_count = max(1, int(self.db.get_setting('rolling_daily_retention', 7) or 7))
        weekly_count = max(1, int(self.db.get_setting('rolling_weekly_retention', 4) or 4))
        monthly_count = max(1, int(self.db.get_setting('rolling_monthly_retention', 12) or 12))
        return {
            'daily': daily_count,
            'weekly': weekly_count * 7,
            'monthly': monthly_count * 30,
            'archive': None,
        }

    def get_rotation_status(self) -> Dict:
        """Return current GFS retention configuration and last completed job."""
        return {
            'enabled': self.db.get_bool_setting('rolling_backup_enabled', False),
            'daily_retention': self.db.get_setting('rolling_daily_retention', 7),
            'weekly_retention': self.db.get_setting('rolling_weekly_retention', 4),
            'monthly_retention': self.db.get_setting('rolling_monthly_retention', 12),
            'last_completed_job': self.db.get_last_completed_job(),
            'status': 'ready',
        }

    def evaluate_retention(self, now: Optional[datetime] = None, apply: bool = False) -> Dict:
        """Evaluate GFS retention across tapes and backup sets without deleting data.

        Protects:
        - Any cartridge with ``worm_lock = 1``.
        - Any cartridge in the ``archive`` pool.
        - Any cartridge holding a full backup base that still has unexpired incremental dependents.
        """
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        retention_days = self._retention_days()

        tapes = self.db.get_tape_inventory() if hasattr(self.db, 'get_tape_inventory') else []
        tape_by_bc = {t['barcode']: dict(t) for t in tapes if t.get('barcode')}

        # Determine tapes protected by unexpired incremental dependents
        import json
        protected_by_chain: Set[str] = set()
        if hasattr(self.db, 'get_backup_sets'):
            backup_sets = self.db.get_backup_sets() or []
        elif hasattr(self.db, 'list_backup_sets'):
            backup_sets = self.db.list_backup_sets() or []
        else:
            backup_sets = []
        for bset in backup_sets:
            bset_id = bset.get('id')
            if not bset_id or not hasattr(self.db, 'get_backup_snapshots'):
                continue
            snaps = self.db.get_backup_snapshots(bset_id) or []
            full_tapes: Set[str] = set()
            has_unexpired_inc = False
            for snap in snaps:
                snap_dt = _parse_dt(snap.get('created_at'))
                snap_pool = classify_gfs_pool(snap_dt, bset.get('media_pool'))
                days = retention_days.get(snap_pool)
                snap_expired = bool(days is not None and snap_dt is not None and ref_now >= snap_dt + timedelta(days=days))
                snap_barcodes: Set[str] = set()
                raw_map = snap.get('tape_map')
                if isinstance(raw_map, str) and raw_map.strip():
                    try:
                        raw_map = json.loads(raw_map)
                    except Exception:
                        raw_map = {}
                if isinstance(raw_map, dict):
                    snap_barcodes.update(str(k) for k in raw_map.keys() if k)
                raw_tapes = snap.get('tapes') or []
                if isinstance(raw_tapes, str):
                    try:
                        raw_tapes = json.loads(raw_tapes)
                    except Exception:
                        raw_tapes = []
                if isinstance(raw_tapes, list):
                    snap_barcodes.update(str(t) for t in raw_tapes if t)
                mode = (snap.get('backup_mode') or '').lower()
                if not mode and snap.get('job_id') and hasattr(self.db, 'get_job'):
                    jrow = self.db.get_job(snap['job_id'])
                    if jrow:
                        mode = str(jrow.get('backup_mode') or '').lower()
                if not mode:
                    mode = 'full'
                if mode == 'full':
                    full_tapes.update(snap_barcodes)
                elif not snap_expired:
                    has_unexpired_inc = True
            if has_unexpired_inc:
                protected_by_chain.update(full_tapes)

        evaluated: List[Dict] = []
        eligible_barcodes: List[str] = []
        transitioned: List[str] = []

        for barcode, tape in sorted(tape_by_bc.items()):
            if tape.get('is_cleaning_tape'):
                continue
            base_dt = _parse_dt(tape.get('last_write') or tape.get('created_at'))
            pool = classify_gfs_pool(base_dt, tape.get('media_pool'))
            explicit_exp = _parse_dt(tape.get('retention_expires_at'))
            days = retention_days.get(pool)
            if explicit_exp is not None:
                expires_at = explicit_exp
            elif days is not None and base_dt is not None:
                expires_at = base_dt + timedelta(days=days)
            else:
                expires_at = None

            is_worm = bool(tape.get('worm_lock'))
            chain_protected = barcode in protected_by_chain
            is_expired = expires_at is not None and ref_now >= expires_at
            status = tape.get('status') or 'unknown'

            reason = 'active'
            eligible = False
            if is_worm:
                reason = 'worm_locked'
            elif pool == 'archive':
                reason = 'archive_pool'
            elif chain_protected:
                reason = 'incremental_dependency'
            elif status in ('reclaimable', 'scratch'):
                reason = f'already_{status}'
            elif is_expired:
                reason = 'expired'
                eligible = True
                eligible_barcodes.append(barcode)

            if apply and eligible:
                self.db.execute(
                    "UPDATE tapes SET status = 'reclaimable', media_pool = ? WHERE barcode = ? AND worm_lock = 0",
                    (pool, barcode),
                )
                transitioned.append(barcode)
            elif apply and not tape.get('media_pool'):
                self.db.execute(
                    "UPDATE tapes SET media_pool = ? WHERE barcode = ?",
                    (pool, barcode),
                )

            evaluated.append({
                'barcode': barcode,
                'media_pool': pool,
                'expires_at': expires_at.isoformat().replace('+00:00', 'Z') if expires_at else None,
                'worm_locked': is_worm,
                'chain_protected': chain_protected,
                'eligible_for_reclaim': eligible,
                'reason': reason,
                'current_status': status,
            })

        if apply:
            self.db.commit()

        return {
            'evaluated_at': ref_now.isoformat().replace('+00:00', 'Z'),
            'applied': bool(apply),
            'retention_days': retention_days,
            'tapes': evaluated,
            'eligible_barcodes': eligible_barcodes,
            'transitioned_to_reclaimable': transitioned,
        }
