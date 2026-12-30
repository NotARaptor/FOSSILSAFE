"""Dynamic multi-drive allocator separating changer robotics mutex from per-drive I/O locks."""
import threading
from typing import Dict, Optional, Tuple


class DriveAllocator:
    """Coordinates concurrent multi-drive access per library without hardcoding drive 0."""

    def __init__(self, tape_controller=None, reservation_manager=None, drive_count: int = 1):
        self.tape_controller = tape_controller
        self.reservations = reservation_manager
        self._default_drive_count = max(1, int(drive_count or 1))
        self._meta_lock = threading.Lock()
        self._changer_locks: Dict[str, threading.Lock] = {}
        self._drive_locks: Dict[Tuple[str, int], threading.Lock] = {}

    def _get_drive_count(self) -> int:
        if self.tape_controller is not None:
            devices = getattr(self.tape_controller, "drive_devices", None)
            if isinstance(devices, (list, tuple, dict)) and len(devices) > 0:
                return len(devices)
        return self._default_drive_count

    def _get_blocked_drives(self) -> set:
        if self.tape_controller is not None and hasattr(self.tape_controller, "get_drive_release_blocks"):
            try:
                blocks = self.tape_controller.get_drive_release_blocks() or {}
                return {int(k) for k in blocks.keys()}
            except Exception:
                return set()
        return set()

    def changer_lock(self, library_id: str = "default") -> threading.Lock:
        """Serialized mutex for robotic changer (`mtx`) operations in a library."""
        key = str(library_id or "default")
        with self._meta_lock:
            lock = self._changer_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._changer_locks[key] = lock
            return lock

    def drive_lock(self, drive_index: int, library_id: str = "default") -> threading.Lock:
        """Per-drive I/O lock enabling concurrent reads/writes across distinct drives."""
        key = (str(library_id or "default"), int(drive_index))
        with self._meta_lock:
            lock = self._drive_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._drive_locks[key] = lock
            return lock

    def allocate_drive(
        self,
        operation: str,
        owner_id,
        preferred_drive: Optional[int] = None,
        library_id: str = "default",
    ) -> Optional[int]:
        """Select and reserve the first available non-blocked drive in `library_id`."""
        count = self._get_drive_count()
        blocked = self._get_blocked_drives()
        candidates = []
        if preferred_drive is not None and 0 <= int(preferred_drive) < count:
            candidates.append(int(preferred_drive))
        for idx in range(count):
            if idx not in candidates:
                candidates.append(idx)

        for idx in candidates:
            if idx in blocked:
                continue
            if self.reservations is not None:
                acquired, _ = self.reservations.acquire(
                    idx, operation, owner_id, library_id=library_id
                )
                if acquired:
                    return idx
            else:
                lock = self.drive_lock(idx, library_id)
                if lock.acquire(blocking=False):
                    return idx
        return None

    def release_drive(
        self,
        drive_index: int,
        owner_id,
        library_id: str = "default",
    ) -> None:
        """Release a previously allocated drive reservation or lock."""
        if self.reservations is not None:
            self.reservations.release(int(drive_index), owner_id, library_id=library_id)
        else:
            lock = self.drive_lock(int(drive_index), library_id)
            if lock.locked():
                try:
                    lock.release()
                except RuntimeError:
                    pass
