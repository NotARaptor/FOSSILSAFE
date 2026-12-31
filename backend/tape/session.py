"""Managed context manager for acquiring, loading, mounting, and safely releasing tape drives."""

import logging
from typing import Callable, Optional

from backend.drive_reservations import drive_reservations

logger = logging.getLogger(__name__)


class TapeSession:
    """
    Context manager encapsulating library resolution, reservation ownership,
    load/mount, and safe unmount-before-unload cleanup.

    Never unloads a cartridge when LTFS unmount fails.
    """

    def __init__(
        self,
        tape_controller,
        barcode: str,
        owner_type: str,
        owner_id: object,
        drive: int = 0,
        library_manager=None,
        detail: str = "",
        mount: bool = True,
        eject: Optional[bool] = None,
        load: bool = True,
        reserve: bool = True,
        existing_reservation_owner: Optional[object] = None,
        status_callback: Optional[Callable[[str, str], None]] = None,
    ):
        self.base_controller = tape_controller
        self.library_manager = library_manager
        self.barcode = barcode
        self.owner_type = owner_type
        self.owner_id = owner_id
        self.drive = drive
        self.detail = detail or barcode
        self.mount = mount
        self.eject = eject
        self.load = load
        self.reserve = reserve
        self.existing_reservation_owner = existing_reservation_owner
        self.status_callback = status_callback

        self.controller = tape_controller
        self.library_id = getattr(tape_controller, "library_id", None) or "default"
        self.reserved = False
        self.loaded = False
        self.mount_point: Optional[str] = None
        self.unmount_error: Optional[Exception] = None
        self.unload_error: Optional[Exception] = None

    def _emit_phase(self, phase: str, message: str) -> None:
        cb = self.status_callback
        if cb is None:
            return
        try:
            cb(phase, message)
        except Exception as exc:
            logger.debug("TapeSession status_callback failed (%s): %s", phase, exc)

    def mount_volume(self) -> str:
        self._emit_phase("mounting", f"Mounting LTFS volume on {self.barcode} (drive {self.drive})...")
        try:
            mount_point = self.controller.mount_ltfs(self.barcode, self.drive)
        except TypeError:
            mount_point = self.controller.mount_ltfs(self.barcode)
        if not mount_point:
            raise RuntimeError(f"mount_ltfs returned empty mount point for {self.barcode}")
        self.mount_point = mount_point
        return mount_point

    def __enter__(self) -> "TapeSession":
        if self.library_manager is not None:
            found = self.library_manager.find_controller_for_tape(self.barcode)
            if found is not None:
                self.controller = found
        self.library_id = getattr(self.controller, "library_id", None) or "default"

        reuse_existing = False
        if self.existing_reservation_owner is not None:
            existing = drive_reservations.get_reservation(self.drive, library_id=self.library_id)
            if existing is not None and existing.get("owner_id") == self.existing_reservation_owner:
                reuse_existing = True

        if self.reserve and not reuse_existing:
            acquired, busy_reason = drive_reservations.acquire(
                self.drive,
                self.owner_type,
                self.owner_id,
                detail=self.detail,
                library_id=self.library_id,
            )
            if not acquired:
                raise RuntimeError(busy_reason or f"Drive {self.drive} is busy")
            self.reserved = True

        try:
            if self.load:
                self._emit_phase("loading", f"Loading tape {self.barcode} into drive {self.drive}...")
                try:
                    load_res = self.controller.load_tape(self.barcode, self.drive)
                except TypeError:
                    load_res = self.controller.load_tape(self.barcode)
                if load_res is False:
                    raise RuntimeError(f"load_tape returned False for {self.barcode}")
            self.loaded = True

            if self.mount:
                self.mount_volume()
            return self
        except Exception:
            self._cleanup()
            raise

    def _cleanup(self) -> None:
        unmount_ok = True
        if self.mount_point:
            self._emit_phase("flushing_ltfs", f"Flushing LTFS index and unmounting {self.barcode}...")
            try:
                res = self.controller.unmount_ltfs(self.mount_point, self.drive)
                if res is False:
                    unmount_ok = False
                    self.unmount_error = RuntimeError(f"unmount_ltfs returned False for {self.barcode}")
            except TypeError:
                try:
                    res = self.controller.unmount_ltfs(self.mount_point)
                    if res is False:
                        unmount_ok = False
                        self.unmount_error = RuntimeError(f"unmount_ltfs returned False for {self.barcode}")
                except TypeError:
                    try:
                        res = self.controller.unmount_ltfs(drive=self.drive)
                        if res is False:
                            unmount_ok = False
                            self.unmount_error = RuntimeError(f"unmount_ltfs returned False for {self.barcode}")
                    except Exception as exc:
                        unmount_ok = False
                        self.unmount_error = exc
                except Exception as exc:
                    unmount_ok = False
                    self.unmount_error = exc
            except Exception as exc:
                unmount_ok = False
                self.unmount_error = exc
            if not unmount_ok:
                logger.warning("Skipping unload for %s: unmount failed (%s)", self.barcode, self.unmount_error)

        if self.loaded and unmount_ok:
            self._emit_phase("unloading", f"Ejecting and unloading {self.barcode} from drive {self.drive}...")
            try:
                should_eject = self.eject
                if should_eject is None and hasattr(self.controller, "should_eject_after_job"):
                    should_eject = self.controller.should_eject_after_job()
                if should_eject is False:
                    try:
                        res = self.controller.unload_tape(drive=self.drive, eject=False)
                    except TypeError:
                        res = self.controller.unload_tape(drive=self.drive)
                else:
                    try:
                        res = self.controller.unload_tape(drive=self.drive)
                    except TypeError:
                        res = self.controller.unload_tape()
                if res is False:
                    self.unload_error = RuntimeError(f"unload_tape returned False for {self.barcode}")
            except Exception as exc:
                self.unload_error = exc
                logger.warning("Failed to unload %s: %s", self.barcode, exc)

        if self.reserved:
            drive_reservations.release(self.drive, self.owner_id, library_id=self.library_id)
            self.reserved = False

    def __exit__(self, exc_type, exc, tb) -> None:
        self._cleanup()
