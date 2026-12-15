"""Per-drive runtime reservation manager for coordinating tape operations."""

import threading
import time
from typing import Dict, Optional, Tuple


class DriveReservationManager:
    """Thread-safe reservation table keyed by integer drive index."""

    def __init__(self):
        self._lock = threading.Lock()
        self._reservations: Dict[int, Dict[str, object]] = {}

    def acquire(
        self,
        drive: int,
        owner_type: str,
        owner_id: int,
        detail: str = "",
    ) -> Tuple[bool, Optional[str]]:
        """Acquire a reservation for `drive`, returning (acquired, reason_if_busy)."""
        with self._lock:
            existing = self._reservations.get(drive)
            if existing is not None:
                if existing.get("owner_type") == owner_type and existing.get("owner_id") == owner_id:
                    return True, None
                elapsed = max(0, int(time.time() - float(existing.get("started_at", time.time()))))
                holder = f"{existing.get('owner_type')} #{existing.get('owner_id')}"
                extra = existing.get("detail")
                msg = f"Drive {drive} is busy: {holder} (running for {elapsed}s"
                if extra:
                    msg += f", {extra}"
                msg += ")"
                return False, msg

            self._reservations[drive] = {
                "owner_type": owner_type,
                "owner_id": owner_id,
                "detail": detail,
                "started_at": time.time(),
            }
            return True, None

    def release(self, drive: int, owner_id: Optional[int] = None) -> None:
        """Release the reservation on `drive` if held (optionally matching `owner_id`)."""
        with self._lock:
            existing = self._reservations.get(drive)
            if existing is None:
                return
            if owner_id is not None and existing.get("owner_id") != owner_id:
                return
            self._reservations.pop(drive, None)

    def get_reservation(self, drive: int) -> Optional[Dict[str, object]]:
        """Return a shallow copy of the current reservation for `drive`, if any."""
        with self._lock:
            existing = self._reservations.get(drive)
            return dict(existing) if existing is not None else None


drive_reservations = DriveReservationManager()
