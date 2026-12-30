"""Atomic POSIX filesystem primitives for verified source relocation and deletion.

All operations require genuine kernel primitives without lstat+rename fallbacks.
On unsupported platforms or filesystems, calls fail closed by raising
``UnsupportedAtomicPrimitiveError``.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import fcntl
import os
import platform
import stat
import tempfile
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

QUARANTINE_DIR_NAME = ".fossilsafe-quarantine"

# Linux renameat2(2) flag: fail with EEXIST if target already exists.
RENAME_NOREPLACE = 1

# Linux syscall numbers for renameat2(2) when libc wrapper is unavailable.
_SYS_RENAMEAT2 = {
    "x86_64": 316,
    "aarch64": 276,
    "arm64": 276,
    "armv7l": 382,
    "i686": 353,
    "i386": 353,
    "ppc64le": 357,
    "s390x": 347,
    "riscv64": 276,
}

# Linux fcntl(2) lease constants (may be absent on non-Linux Python builds).
_F_SETLEASE = getattr(fcntl, "F_SETLEASE", 1024)
_F_WRLCK = getattr(fcntl, "F_WRLCK", 1)
_F_UNLCK = getattr(fcntl, "F_UNLCK", 2)


class AtomicPrimitiveError(OSError):
    """Base error for atomic POSIX operations."""


class UnsupportedAtomicPrimitiveError(AtomicPrimitiveError):
    """Raised when the OS, kernel, or filesystem lacks required atomic primitives."""


class ActiveWriterError(AtomicPrimitiveError):
    """Raised when another open descriptor prevents acquiring an exclusive lease."""


class LeaseUnavailableError(UnsupportedAtomicPrimitiveError):
    """Raised when filesystem write leases (F_SETLEASE) are unsupported."""


@dataclass(frozen=True)
class FileIdentity:
    """Stable inode and metadata tuple recorded across verification stages."""

    st_dev: int
    st_ino: int
    st_size: int
    st_mtime_ns: int
    st_ctime_ns: int
    st_nlink: int

    def to_dict(self) -> dict:
        return {
            "st_dev": self.st_dev,
            "st_ino": self.st_ino,
            "st_size": self.st_size,
            "st_mtime_ns": self.st_mtime_ns,
            "st_ctime_ns": self.st_ctime_ns,
            "st_nlink": self.st_nlink,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "FileIdentity":
        return cls(
            st_dev=int(data["st_dev"]),
            st_ino=int(data["st_ino"]),
            st_size=int(data["st_size"]),
            st_mtime_ns=int(data["st_mtime_ns"]),
            st_ctime_ns=int(data["st_ctime_ns"]),
            st_nlink=int(data["st_nlink"]),
        )


@dataclass
class MoveCapabilityReport:
    """Runtime capability evidence required before permitting verified Move."""

    supported: bool
    backend: str
    same_filesystem: bool = False
    has_rename_noreplace: bool = False
    has_nofollow: bool = False
    has_write_lease: bool = False
    snapshot_verified: bool = False
    reasons: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "supported": self.supported,
            "backend": self.backend,
            "same_filesystem": self.same_filesystem,
            "has_rename_noreplace": self.has_rename_noreplace,
            "has_nofollow": self.has_nofollow,
            "has_write_lease": self.has_write_lease,
            "snapshot_verified": self.snapshot_verified,
            "reasons": list(self.reasons),
        }


def is_quarantine_path(rel_path: str) -> bool:
    """Return True if any path segment matches the quarantine directory name."""
    norm = (rel_path or "").replace("\\", "/")
    return QUARANTINE_DIR_NAME in [part for part in norm.split("/") if part]


def split_safe_relative_path(rel_path: str) -> Tuple[List[str], str]:
    """Validate and split a relative POSIX path into (parent_parts, leaf_name)."""
    if not isinstance(rel_path, str) or not rel_path or "\x00" in rel_path:
        raise ValueError("Invalid relative path")
    if rel_path.startswith("/") or rel_path.startswith("\\"):
        raise ValueError("Absolute paths are not permitted")
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p]
    if not parts:
        raise ValueError("Empty relative path")
    for part in parts:
        if part in (".", ".."):
            raise ValueError(f"Unsafe path segment: {part!r}")
    return parts[:-1], parts[-1]


def file_identity_from_fd(fd: int) -> FileIdentity:
    """Capture a FileIdentity tuple from an open file descriptor."""
    st = os.fstat(fd)
    return FileIdentity(
        st_dev=st.st_dev,
        st_ino=st.st_ino,
        st_size=st.st_size,
        st_mtime_ns=st.st_mtime_ns,
        st_ctime_ns=st.st_ctime_ns,
        st_nlink=st.st_nlink,
    )


def same_identity(a: FileIdentity, b: FileIdentity, *, include_ctime: bool = True) -> bool:
    """Compare two FileIdentity tuples, optionally excluding ctime."""
    if (
        a.st_dev != b.st_dev
        or a.st_ino != b.st_ino
        or a.st_size != b.st_size
        or a.st_mtime_ns != b.st_mtime_ns
        or a.st_nlink != b.st_nlink
    ):
        return False
    if include_ctime and a.st_ctime_ns != b.st_ctime_ns:
        return False
    return True


def open_root_dir(root_path: str) -> int:
    """Open a root directory with O_RDONLY | O_DIRECTORY | O_NOFOLLOW."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    return os.open(root_path, flags)


def open_dir_nofollow(root_fd: int, parts: List[str], *, create: bool = False, mode: int = 0o700) -> int:
    """Traverse directory segments step-by-step refusing symlinks at every hop."""
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    cur_fd = os.dup(root_fd)
    try:
        for seg in parts:
            if not seg or seg in (".", "..") or "/" in seg or "\x00" in seg:
                raise ValueError(f"Unsafe directory segment: {seg!r}")
            try:
                next_fd = os.open(seg, dir_flags, dir_fd=cur_fd)
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(seg, mode, dir_fd=cur_fd)
                next_fd = os.open(seg, dir_flags, dir_fd=cur_fd)
            os.close(cur_fd)
            cur_fd = next_fd
        return cur_fd
    except Exception:
        os.close(cur_fd)
        raise


def open_file_nofollow(root_fd: int, rel_path: str) -> Tuple[int, FileIdentity]:
    """Open a regular single-link file relative to root_fd without following symlinks."""
    parent_parts, leaf = split_safe_relative_path(rel_path)
    parent_fd = open_dir_nofollow(root_fd, parent_parts, create=False)
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(leaf, flags, dir_fd=parent_fd)
    finally:
        os.close(parent_fd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Not a regular file: {rel_path}")
        ident = file_identity_from_fd(fd)
        return fd, ident
    except Exception:
        os.close(fd)
        raise


def _load_libc() -> Optional[ctypes.CDLL]:
    if platform.system() != "Linux":
        return None
    name = ctypes.util.find_library("c") or "libc.so.6"
    try:
        return ctypes.CDLL(name, use_errno=True)
    except OSError:
        return None


def renameat2_noreplace(src_dir_fd: int, src_name: str, dst_dir_fd: int, dst_name: str) -> None:
    """Atomically rename without overwriting destination using Linux renameat2(RENAME_NOREPLACE).

    Never falls back to lstat() + rename().
    """
    libc = _load_libc()
    if libc is None:
        raise UnsupportedAtomicPrimitiveError(
            errno.ENOSYS,
            "Atomic renameat2(RENAME_NOREPLACE) requires Linux",
        )

    src_b = os.fsencode(src_name)
    dst_b = os.fsencode(dst_name)

    ctypes.set_errno(0)
    rc: int
    if hasattr(libc, "renameat2"):
        fn = libc.renameat2
        fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        fn.restype = ctypes.c_int
        rc = fn(src_dir_fd, src_b, dst_dir_fd, dst_b, RENAME_NOREPLACE)
    else:
        nr = _SYS_RENAMEAT2.get(platform.machine().lower())
        if nr is None or not hasattr(libc, "syscall"):
            raise UnsupportedAtomicPrimitiveError(
                errno.ENOSYS,
                f"No renameat2 syscall number registered for architecture {platform.machine()}",
            )
        fn = libc.syscall
        fn.argtypes = [
            ctypes.c_long,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        ]
        fn.restype = ctypes.c_long
        rc = int(fn(nr, src_dir_fd, src_b, dst_dir_fd, dst_b, RENAME_NOREPLACE))

    if rc != 0:
        err = ctypes.get_errno() or errno.EIO
        msg = os.strerror(err)
        if err in (errno.ENOSYS, errno.ENOTSUP, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP), errno.EINVAL):
            raise UnsupportedAtomicPrimitiveError(err, f"renameat2(RENAME_NOREPLACE) unsupported: {msg}")
        raise OSError(err, msg, src_name, dst_name)


def try_acquire_write_lease(fd: int) -> None:
    """Acquire a Linux exclusive write lease (F_SETLEASE, F_WRLCK) on an open descriptor."""
    if platform.system() != "Linux":
        raise LeaseUnavailableError(errno.ENOSYS, "F_SETLEASE write leases require Linux")
    try:
        fcntl.fcntl(fd, _F_SETLEASE, _F_WRLCK)
    except OSError as exc:
        if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
            raise ActiveWriterError(exc.errno, "Another process holds an open descriptor") from exc
        if exc.errno in (errno.ENOTSUP, errno.ENOSYS, errno.EINVAL, errno.EPERM, errno.EACCES):
            raise LeaseUnavailableError(exc.errno, f"F_SETLEASE unavailable: {exc.strerror}") from exc
        raise


def release_write_lease(fd: int) -> None:
    """Release a Linux file lease if currently held."""
    if platform.system() != "Linux":
        return
    try:
        fcntl.fcntl(fd, _F_SETLEASE, _F_UNLCK)
    except OSError:
        pass


def unlink_at(dir_fd: int, name: str) -> None:
    """Remove a single directory entry relative to dir_fd."""
    os.unlink(name, dir_fd=dir_fd)


def probe_local_move_capabilities(
    source_root: str,
    quarantine_root: Optional[str] = None,
    *,
    snapshot_verified: bool = False,
) -> MoveCapabilityReport:
    """Run concrete runtime probes to prove whether safe Move primitives exist."""
    reasons: List[str] = []
    has_nofollow = hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY")
    if not has_nofollow:
        reasons.append("OS lacks O_NOFOLLOW/O_DIRECTORY support")

    q_root = quarantine_root or os.path.join(source_root, QUARANTINE_DIR_NAME)
    same_fs = False
    has_noreplace = False
    has_lease = False

    try:
        src_st = os.stat(source_root)
    except OSError as exc:
        return MoveCapabilityReport(
            supported=False,
            backend="local",
            reasons=[f"Cannot stat source root: {exc}"],
        )

    probe_dir = q_root if os.path.isdir(q_root) else source_root
    try:
        dst_st = os.stat(probe_dir)
        same_fs = src_st.st_dev == dst_st.st_dev
        if not same_fs:
            reasons.append("Quarantine directory is on a different filesystem from source root")
    except OSError as exc:
        reasons.append(f"Cannot stat quarantine root: {exc}")

    if platform.system() != "Linux":
        reasons.append("Kernel lacks Linux renameat2(RENAME_NOREPLACE) and F_SETLEASE primitives")
    elif same_fs and has_nofollow:
        tmp_dir = None
        try:
            tmp_dir = tempfile.mkdtemp(prefix=".fsafe_probe_", dir=probe_dir)
            dfd = open_root_dir(tmp_dir)
            try:
                src_name = "src"
                dst_name = "dst"
                exist_name = "exist"
                fd_s = os.open(src_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=dfd)
                try:
                    os.write(fd_s, b"p")
                finally:
                    os.close(fd_s)
                fd_e = os.open(exist_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=dfd)
                os.close(fd_e)

                # Confirm RENAME_NOREPLACE refuses overwriting an existing file.
                try:
                    renameat2_noreplace(dfd, src_name, dfd, exist_name)
                    reasons.append("renameat2(RENAME_NOREPLACE) unexpectedly overwrote existing target")
                except FileExistsError:
                    renameat2_noreplace(dfd, src_name, dfd, dst_name)
                    has_noreplace = True
                except UnsupportedAtomicPrimitiveError as exc:
                    reasons.append(str(exc))

                if has_noreplace:
                    if snapshot_verified:
                        has_lease = True
                    else:
                        fd_l = os.open(dst_name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dfd)
                        try:
                            try_acquire_write_lease(fd_l)
                            has_lease = True
                            release_write_lease(fd_l)
                        except LeaseUnavailableError as exc:
                            reasons.append(str(exc))
                        except ActiveWriterError as exc:
                            reasons.append(str(exc))
                        finally:
                            os.close(fd_l)
            finally:
                os.close(dfd)
        except Exception as exc:
            reasons.append(f"Atomic capability probe failed: {exc}")
        finally:
            if tmp_dir and os.path.isdir(tmp_dir):
                for entry in os.listdir(tmp_dir):
                    try:
                        os.unlink(os.path.join(tmp_dir, entry))
                    except OSError:
                        pass
                try:
                    os.rmdir(tmp_dir)
                except OSError:
                    pass

    supported = bool(same_fs and has_nofollow and has_noreplace and (has_lease or snapshot_verified))
    return MoveCapabilityReport(
        supported=supported,
        backend="local",
        same_filesystem=same_fs,
        has_rename_noreplace=has_noreplace,
        has_nofollow=has_nofollow,
        has_write_lease=has_lease,
        snapshot_verified=snapshot_verified,
        reasons=reasons,
    )
