"""Tests for offline MediaInfo extraction, thumbnail/proxy sandboxing, and cache quotas."""

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
import pytest
from flask import Flask, g

from backend.database import Database
from backend.routes.media import media_bp
from backend.services.media_indexer import MediaIndexer


def test_media_indexer_sandboxing_metadata_and_failures(tmp_path, monkeypatch):
    db = Database(str(tmp_path / "media.db"))
    cache_dir = tmp_path / "cache"
    commands = []

    def _fake_runner(cmd, **kw):
        assert kw.get("shell") is False
        assert kw.get("timeout", 0) > 0
        commands.append(cmd)
        if "ffprobe" in cmd[0]:
            assert "-protocol_whitelist" in cmd
            idx = cmd.index("-protocol_whitelist")
            assert cmd[idx + 1] == "file,pipe"
            if "corrupt" in cmd[-1]:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=15)
            out = {
                "format": {"format_name": "mov,mp4,m4a", "duration": "12.5", "tags": {"timecode": "01:00:00:00"}},
                "streams": [
                    {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080, "r_frame_rate": "24000/1001"},
                    {"codec_type": "audio", "codec_name": "aac", "channels": 2},
                ],
            }
            return SimpleNamespace(returncode=0, stdout=json.dumps(out), stderr="")
        if "ffmpeg" in cmd[0]:
            assert "-protocol_whitelist" in cmd
            Path(cmd[-1]).write_bytes(b"\xff\xd8\xff\xe0fakejpeg")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="unknown")

    monkeypatch.setattr("backend.services.media_indexer.shutil.which", lambda name: f"/usr/bin/{name}" if name in ("ffprobe", "ffmpeg") else None)
    indexer = MediaIndexer(db, cache_dir, max_cache_bytes=1024 * 1024, runner=_fake_runner)

    clip_path = tmp_path / "clip.mov"
    clip_path.write_bytes(b"fake-video")
    corrupt_path = tmp_path / "corrupt.mov"
    corrupt_path.write_bytes(b"fake-corrupt")
    ok_res = indexer.index_file(str(clip_path), job_id=1, tape_barcode="FS0001L8", rel_path="reel/clip.mov")
    assert ok_res["status"] == "indexed"
    assert ok_res["codec"] == "h264"
    assert ok_res["width"] == 1920
    assert ok_res["height"] == 1080
    assert ok_res["timecode"] == "01:00:00:00"
    assert ok_res["thumbnail_relpath"].startswith("thumbs/")

    # Corrupt/timed-out file must be non-fatal and recorded as failed.
    bad_res = indexer.index_file(str(corrupt_path), job_id=1, tape_barcode="FS0001L8", rel_path="reel/corrupt.mov")
    assert bad_res["status"] == "failed"
    assert "timed out" in bad_res["error"]

    # Non-media file skipped cleanly.
    skip = indexer.index_file(str(tmp_path / "notes.txt"), job_id=1, tape_barcode="FS0001L8", rel_path="notes.txt")
    assert skip["status"] == "skipped"

    # Path traversal refused.
    assert indexer.resolve_cached_file("../../etc/passwd") == (None, None)
    assert indexer.resolve_cached_file("/etc/passwd") == (None, None)


def test_media_cache_prune_and_routes(tmp_path):
    db = Database(str(tmp_path / "media_api.db"))
    cache_dir = tmp_path / "cache"
    indexer = MediaIndexer(db, cache_dir, max_cache_bytes=50)
    t1 = cache_dir / "thumbs" / "old.jpg"
    t2 = cache_dir / "thumbs" / "new.jpg"
    t1.write_bytes(b"X" * 30)
    os.utime(t1, (1000, 1000))
    t2.write_bytes(b"Y" * 30)
    os.utime(t2, (2000, 2000))

    prune = indexer.prune_cache(max_bytes=40)
    assert prune["removed_files"] == 1
    assert not t1.exists()
    assert t2.exists()

    conn = db._get_conn()
    conn.execute(
        "INSERT INTO media_assets (job_id, tape_barcode, rel_path, media_type, codec, width, height, duration_sec, thumbnail_relpath, status) "
        "VALUES (1, 'FS0001L8', 'shot.mov', 'video', 'prores', 3840, 2160, 60.0, 'thumbs/new.jpg', 'indexed')"
    )
    conn.commit()
    asset_id = conn.execute("SELECT id FROM media_assets").fetchone()[0]

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.media_indexer = indexer

    @app.before_request
    def _auth():
        g.session = SimpleNamespace(user_id=1, username="admin", role="admin", token="tok")
        g.current_user = {"id": 1, "username": "admin", "role": "admin"}

    app.register_blueprint(media_bp)
    client = app.test_client()

    sr = client.get("/api/media/search?codec=prores&min_width=3000")
    assert sr.status_code == 200
    assert sr.get_json()["data"]["total"] == 1

    tr = client.get(f"/api/media/assets/{asset_id}/thumbnail")
    assert tr.status_code == 200
    assert tr.headers["Content-Type"] == "image/jpeg"
    assert tr.headers["X-Content-Type-Options"] == "nosniff"

    stats = client.get("/api/media/cache/stats")
    assert stats.status_code == 200
    assert stats.get_json()["data"]["total_bytes"] == 30

    pr = client.post("/api/media/cache/prune", json={"max_bytes": 100})
    assert pr.status_code == 200
