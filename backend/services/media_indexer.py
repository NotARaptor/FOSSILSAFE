"""Opt-in offline media metadata extraction, thumbnailing, and proxy cache.

Treats ffprobe/ffmpeg/mediainfo as untrusted-input parsers:
- shell=False
- -protocol_whitelist file,pipe (network protocols disabled)
- strict timeouts & Unix resource limits (RLIMIT_CPU / RLIMIT_AS)
- non-fatal per-file error handling
- quota-bounded, realpath-confined local cache directory
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import resource
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

MEDIA_EXTENSIONS = frozenset({
    ".mov", ".mp4", ".mxf", ".mkv", ".avi", ".webm", ".m4v", ".mts", ".m2ts", ".r3d", ".braw",
    ".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".dpx", ".exr",
    ".wav", ".flac", ".aiff", ".aif", ".mp3", ".aac", ".m4a",
})
IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".dpx", ".exr"})
AUDIO_EXTENSIONS = frozenset({".wav", ".flac", ".aiff", ".aif", ".mp3", ".aac", ".m4a"})

ALLOWED_PREVIEW_MIMES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".png": "image/png",
    ".mp4": "video/mp4",
}

DEFAULT_MAX_CACHE_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB
DEFAULT_TIMEOUT_SECONDS = 15
DEFAULT_THUMB_WIDTH = 320


def _make_resource_limiter(timeout_sec: int, max_mem_bytes: int = 1536 * 1024 * 1024) -> Callable[[], None]:
    def _apply() -> None:
        try:
            cpu_limit = max(2, int(timeout_sec) + 1)
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit, cpu_limit))
        except Exception:
            pass
        try:
            resource.setrlimit(resource.RLIMIT_AS, (max_mem_bytes, max_mem_bytes))
        except Exception:
            pass
    return _apply


def _parse_fps(rate_str: Optional[str]) -> Optional[float]:
    if not rate_str:
        return None
    if "/" in rate_str:
        num_s, den_s = rate_str.split("/", 1)
        try:
            den = float(den_s)
            if den <= 0:
                return None
            return round(float(num_s) / den, 3)
        except ValueError:
            return None
    try:
        return round(float(rate_str), 3)
    except ValueError:
        return None


def is_media_filename(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in MEDIA_EXTENSIONS


class MediaIndexer:
    """Safely extracts MediaInfo metadata and generates confined offline previews."""

    def __init__(
        self,
        db,
        cache_dir: str | os.PathLike,
        *,
        max_cache_bytes: int = DEFAULT_MAX_CACHE_BYTES,
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
        thumb_width: int = DEFAULT_THUMB_WIDTH,
        generate_proxy: bool = False,
        runner: Optional[Callable[..., subprocess.CompletedProcess]] = None,
    ):
        self.db = db
        self.cache_dir = Path(cache_dir).resolve()
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        (self.cache_dir / "thumbs").mkdir(exist_ok=True)
        (self.cache_dir / "proxies").mkdir(exist_ok=True)
        self.max_cache_bytes = max(1024, int(max_cache_bytes))
        self.timeout_seconds = max(1, int(timeout_seconds))
        self.thumb_width = max(64, min(int(thumb_width), 1280))
        self.generate_proxy = bool(generate_proxy)
        self._runner = runner or subprocess.run

    def _run_tool(self, cmd: List[str]) -> subprocess.CompletedProcess:
        kwargs: Dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "timeout": self.timeout_seconds,
            "shell": False,
            "check": False,
        }
        if os.name == "posix" and self._runner is subprocess.run:
            kwargs["preexec_fn"] = _make_resource_limiter(self.timeout_seconds)
        return self._runner(cmd, **kwargs)

    def probe_file(self, src_path: str) -> Dict[str, Any]:
        """Extract metadata using ffprobe (preferred) or mediainfo JSON fallback."""
        import stat as _stat
        if not src_path or os.path.islink(src_path):
            raise ValueError("Refusing symlink or empty media path")
        st = os.lstat(src_path)
        if not _stat.S_ISREG(st.st_mode):
            raise ValueError("Media path must be a regular file")
        safe_src = os.path.abspath(src_path)
        ext = os.path.splitext(safe_src)[1].lower()
        default_type = "image" if ext in IMAGE_EXTENSIONS else ("audio" if ext in AUDIO_EXTENSIONS else "video")

        ffprobe_bin = shutil.which("ffprobe")
        if ffprobe_bin:
            cmd = [
                ffprobe_bin,
                "-v", "error",
                "-protocol_whitelist", "file,pipe",
                "-allowed_extensions", "NONE",
                "-print_format", "json",
                "-show_format",
                "-show_streams",
                f"file:{safe_src}",
            ]
            res = self._run_tool(cmd)
            if res.returncode == 0 and res.stdout:
                return self._parse_ffprobe_json(json.loads(res.stdout), default_type)
            raise RuntimeError(f"ffprobe failed ({res.returncode}): {(res.stderr or '').strip()[:240]}")

        mediainfo_bin = shutil.which("mediainfo")
        if mediainfo_bin:
            cmd = [mediainfo_bin, "--Output=JSON", "--", safe_src]
            res = self._run_tool(cmd)
            if res.returncode == 0 and res.stdout:
                return self._parse_mediainfo_json(json.loads(res.stdout), default_type)
            raise RuntimeError(f"mediainfo failed ({res.returncode}): {(res.stderr or '').strip()[:240]}")

        raise RuntimeError("Neither ffprobe nor mediainfo is installed")

    @staticmethod
    def _parse_ffprobe_json(data: Dict[str, Any], default_type: str) -> Dict[str, Any]:
        streams = data.get("streams") or []
        fmt = data.get("format") or {}
        vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
        astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
        tags = {**(fmt.get("tags") or {}), **((vstream or {}).get("tags") or {})}
        timecode = tags.get("timecode") or tags.get("TIMECODE")
        duration = None
        raw_dur = fmt.get("duration") or (vstream or {}).get("duration") or (astream or {}).get("duration")
        if raw_dur is not None:
            try:
                duration = round(float(raw_dur), 3)
            except (TypeError, ValueError):
                duration = None
        media_type = "video" if (vstream and default_type != "image") else ("image" if default_type == "image" else ("audio" if astream else default_type))
        return {
            "media_type": media_type,
            "codec": (vstream or astream or {}).get("codec_name"),
            "container": fmt.get("format_name"),
            "width": int(vstream["width"]) if vstream and vstream.get("width") else None,
            "height": int(vstream["height"]) if vstream and vstream.get("height") else None,
            "fps": _parse_fps((vstream or {}).get("r_frame_rate")),
            "duration_sec": duration,
            "audio_channels": int(astream["channels"]) if astream and astream.get("channels") else None,
            "timecode": str(timecode)[:64] if timecode else None,
        }

    @staticmethod
    def _parse_mediainfo_json(data: Dict[str, Any], default_type: str) -> Dict[str, Any]:
        tracks = ((data.get("media") or {}).get("track") or [])
        gen = next((t for t in tracks if t.get("@type") == "General"), {})
        vid = next((t for t in tracks if t.get("@type") == "Video"), {})
        aud = next((t for t in tracks if t.get("@type") == "Audio"), {})
        dur = None
        if gen.get("Duration") is not None:
            try:
                dur = round(float(gen["Duration"]), 3)
            except (TypeError, ValueError):
                dur = None
        return {
            "media_type": "video" if (vid and default_type != "image") else default_type,
            "codec": vid.get("Format") or aud.get("Format"),
            "container": gen.get("Format"),
            "width": int(float(vid["Width"])) if vid.get("Width") else None,
            "height": int(float(vid["Height"])) if vid.get("Height") else None,
            "fps": _parse_fps(str(vid["FrameRate"])) if vid.get("FrameRate") else None,
            "duration_sec": dur,
            "audio_channels": int(float(aud["Channels"])) if aud.get("Channels") else None,
            "timecode": None,
        }

    def _generate_thumbnail(self, src_path: str, asset_key: str) -> Optional[str]:
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            return None
        rel = f"thumbs/{asset_key}.jpg"
        final_path = (self.cache_dir / rel).resolve()
        tmp_path = self.cache_dir / "thumbs" / f".{asset_key}.tmp.jpg"
        cmd = [
            ffmpeg_bin,
            "-y",
            "-v", "error",
            "-threads", "1",
            "-protocol_whitelist", "file,pipe",
            "-i", src_path,
            "-frames:v", "1",
            "-vf", f"scale={self.thumb_width}:-2",
            "-q:v", "4",
            str(tmp_path),
        ]
        res = self._run_tool(cmd)
        if res.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 0:
            os.replace(tmp_path, final_path)
            return rel
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        return None

    def _generate_proxy(self, src_path: str, asset_key: str) -> Optional[str]:
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            return None
        rel = f"proxies/{asset_key}.mp4"
        final_path = (self.cache_dir / rel).resolve()
        tmp_path = self.cache_dir / "proxies" / f".{asset_key}.tmp.mp4"
        cmd = [
            ffmpeg_bin,
            "-y",
            "-v", "error",
            "-threads", "1",
            "-protocol_whitelist", "file,pipe",
            "-i", src_path,
            "-vf", "scale=640:-2",
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-crf", "32",
            "-c:a", "aac",
            "-b:a", "64k",
            "-movflags", "+faststart",
            str(tmp_path),
        ]
        res = self._run_tool(cmd)
        if res.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 0:
            os.replace(tmp_path, final_path)
            return rel
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        return None

    def index_file(
        self,
        src_path: str,
        *,
        job_id: Optional[int],
        tape_barcode: Optional[str],
        rel_path: str,
        archived_file_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Index a single media file without ever raising on corrupt/unsupported inputs."""
        if not is_media_filename(rel_path):
            return {"status": "skipped", "reason": "unsupported_extension", "rel_path": rel_path}

        asset_key = hashlib.sha256(f"{job_id}:{tape_barcode}:{rel_path}".encode("utf-8")).hexdigest()[:32]
        meta: Dict[str, Any] = {}
        thumb_rel: Optional[str] = None
        proxy_rel: Optional[str] = None
        status = "indexed"
        error_msg: Optional[str] = None

        try:
            meta = self.probe_file(src_path)
            if meta.get("media_type") in ("video", "image"):
                try:
                    thumb_rel = self._generate_thumbnail(src_path, asset_key)
                except Exception as tex:
                    logger.debug(f"Thumbnail failed for {rel_path}: {tex}")
            if self.generate_proxy and meta.get("media_type") == "video":
                try:
                    proxy_rel = self._generate_proxy(src_path, asset_key)
                except Exception as pex:
                    logger.debug(f"Proxy generation failed for {rel_path}: {pex}")
        except subprocess.TimeoutExpired:
            status = "failed"
            error_msg = f"Media probe timed out after {self.timeout_seconds}s"
        except Exception as exc:
            status = "failed"
            error_msg = str(exc)[:300]

        conn = self.db._get_conn()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO media_assets (
                archived_file_id, job_id, tape_barcode, rel_path,
                media_type, codec, container, width, height, fps,
                duration_sec, audio_channels, timecode,
                thumbnail_relpath, proxy_relpath, status, error
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                archived_file_id, job_id, tape_barcode, rel_path,
                meta.get("media_type"), meta.get("codec"), meta.get("container"),
                meta.get("width"), meta.get("height"), meta.get("fps"),
                meta.get("duration_sec"), meta.get("audio_channels"), meta.get("timecode"),
                thumb_rel, proxy_rel, status, error_msg,
            ),
        )
        conn.commit()
        asset_id = cursor.lastrowid
        self.prune_cache()
        return {
            "id": asset_id,
            "status": status,
            "rel_path": rel_path,
            "thumbnail_relpath": thumb_rel,
            "proxy_relpath": proxy_rel,
            "error": error_msg,
            **meta,
        }

    def resolve_cached_file(self, relpath: str) -> Tuple[Optional[Path], Optional[str]]:
        """Resolve a cached preview path strictly within ``self.cache_dir``."""
        if not relpath or ".." in Path(relpath).parts or os.path.isabs(relpath):
            return None, None
        raw_candidate = self.cache_dir / relpath
        if raw_candidate.is_symlink():
            return None, None
        candidate = raw_candidate.resolve()
        if self.cache_dir not in candidate.parents:
            return None, None
        if not candidate.is_file():
            return None, None
        mime = ALLOWED_PREVIEW_MIMES.get(candidate.suffix.lower())
        if not mime:
            return None, None
        return candidate, mime

    def get_cache_stats(self) -> Dict[str, Any]:
        total_bytes = 0
        file_count = 0
        for p in self.cache_dir.rglob("*"):
            if p.is_file() and not p.is_symlink():
                try:
                    total_bytes += p.stat().st_size
                    file_count += 1
                except OSError:
                    pass
        return {
            "cache_dir": str(self.cache_dir),
            "file_count": file_count,
            "total_bytes": total_bytes,
            "max_cache_bytes": self.max_cache_bytes,
            "utilization_pct": round((total_bytes / self.max_cache_bytes) * 100.0, 2) if self.max_cache_bytes > 0 else 0.0,
        }

    def prune_cache(self, max_bytes: Optional[int] = None) -> Dict[str, Any]:
        """Evict oldest cached previews until usage is at or below ``max_bytes``."""
        limit = self.max_cache_bytes if max_bytes is None else max(0, int(max_bytes))
        files: List[Tuple[float, int, Path]] = []
        total = 0
        for p in self.cache_dir.rglob("*"):
            if p.is_file() and not p.is_symlink() and not p.name.startswith("."):
                try:
                    st = p.stat()
                    files.append((st.st_mtime, st.st_size, p))
                    total += st.st_size
                except OSError:
                    pass
        removed_files = 0
        removed_bytes = 0
        if total > limit:
            files.sort(key=lambda item: item[0])
            for _, sz, path in files:
                if total <= limit:
                    break
                try:
                    path.unlink()
                    total -= sz
                    removed_bytes += sz
                    removed_files += 1
                except OSError:
                    pass
        return {
            "removed_files": removed_files,
            "removed_bytes": removed_bytes,
            "remaining_bytes": total,
            "max_cache_bytes": limit,
        }
