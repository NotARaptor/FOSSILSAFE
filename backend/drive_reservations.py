"""Per-drive runtime reservation manager for coordinating tape operations."""

import threading
import time
from typing import Dict, Optional, Tuple, Union


class DriveReservationManager:
    """Thread-safe reservation table keyed by (library_id, drive_index)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._reservations: Dict[Tuple[str, int], Dict[str, object]] = {}

    @staticmethod
    def _key(drive: Union[int, Tuple[str, int]], library_id: Optional[str] = None) -> Tuple[str, int]:
        if isinstance(drive, tuple) and len(drive) == 2:
            return (str(drive[0] or "default"), int(drive[1]))
        return (str(library_id or "default"), int(drive))

    def acquire(
        self,
        drive: Union[int, Tuple[str, int]],
        owner_type: str,
        owner_id: object,
        detail: str = "",
        library_id: Optional[str] = None,
    ) -> Tuple[bool, Optional[str]]:
        """Acquire a reservation for `(library_id, drive)`, returning (acquired, reason_if_busy)."""
        key = self._key(drive, library_id)
        with self._lock:
            existing = self._reservations.get(key)
            if existing is not None:
                if existing.get("owner_type") == owner_type and existing.get("owner_id") == owner_id:
                    return True, None
                elapsed = max(0, int(time.time() - float(existing.get("started_at", time.time()))))
                holder = f"{existing.get('owner_type')} #{existing.get('owner_id')}"
                extra = existing.get("detail")
                msg = f"Drive {key[1]} (library {key[0]}) is busy: {holder} (running for {elapsed}s"
                if extra:
                    msg += f", {extra}"
                msg += ")"
                return False, msg

            self._reservations[key] = {
                "owner_type": owner_type,
                "owner_id": owner_id,
                "detail": detail,
                "started_at": time.time(),
            }
            return True, None

    def release(
        self,
        drive: Union[int, Tuple[str, int]],
        owner_id: Optional[object] = None,
        library_id: Optional[str] = None,
    ) -> None:
        """Release the reservation if held (optionally matching `owner_id`)."""
        key = self._key(drive, library_id)
        with self._lock:
            existing = self._reservations.get(key)
            if existing is None:
                return
            if owner_id is not None and existing.get("owner_id") != owner_id:
                return
            self._reservations.pop(key, None)

    def get_reservation(
        self,
        drive: Union[int, Tuple[str, int]],
        library_id: Optional[str] = None,
    ) -> Optional[Dict[str, object]]:
        """Return a shallow copy of the current reservation, if any."""
        key = self._key(drive, library_id)
        with self._lock:
            existing = self._reservations.get(key)
            return dict(existing) if existing is not None else None

    def is_any_reserved(self, library_id: Optional[str] = None) -> bool:
        """Return True if any drive (optionally within `library_id`) is currently reserved."""
        lib = str(library_id or "default") if library_id is not None else None
        with self._lock:
            if lib is None:
                return bool(self._reservations)
            return any(k[0] == lib for k in self._reservations)

    def list_reservations(self, library_id: Optional[str] = None) -> Dict[int, Dict[str, object]]:
        """Return a mapping of `drive_index -> reservation dict` (filtered by `library_id` when given)."""
        lib = str(library_id or "default") if library_id is not None else None
        with self._lock:
            result: Dict[int, Dict[str, object]] = {}
            for (k_lib, k_drive), info in self._reservations.items():
                if lib is None or k_lib == lib:
                    result[k_drive] = {**dict(info), "library_id": k_lib, "drive": k_drive}
            return result


drive_reservations = DriveReservationManager()
