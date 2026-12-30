"""REST API routes for offline media search, previews, and cache quotas."""

from __future__ import annotations

import os
from flask import Blueprint, current_app, request, send_file

from backend.auth import require_role
from backend.routes._deps import resolve_runtime_dep
from backend.services.media_indexer import MediaIndexer
from backend.utils.responses import error_response, success_response

media_bp = Blueprint("media", __name__)


def _get_media_indexer():
    existing = getattr(current_app, "media_indexer", None)
    if existing is not None:
        return existing
    db = resolve_runtime_dep("db")
    if not db:
        return None
    cache_dir = os.path.join(
        os.path.dirname(getattr(db, "db_path", "/var/lib/fossilsafe/lto_backup.db")),
        "media_cache",
    )
    max_mb = int(db.get_setting("media_cache_max_mb", "2048") or 2048)
    indexer = MediaIndexer(db, cache_dir, max_cache_bytes=max_mb * 1024 * 1024)
    current_app.media_indexer = indexer
    return indexer


@media_bp.route("/api/media/search", methods=["GET"])
@require_role("viewer")
def search_media_assets():
    """Search offline indexed media metadata without loading cartridges."""
    db = resolve_runtime_dep("db")
    if not db:
        return error_response("Database unavailable", status_code=503)

    q = (request.args.get("q") or "").strip()
    codec = (request.args.get("codec") or "").strip()
    media_type = (request.args.get("media_type") or "").strip()
    tape_barcode = (request.args.get("tape_barcode") or "").strip()
    min_width = request.args.get("min_width", type=int)
    min_height = request.args.get("min_height", type=int)
    min_duration = request.args.get("min_duration", type=float)
    max_duration = request.args.get("max_duration", type=float)
    try:
        limit = max(1, min(int(request.args.get("limit", 100) or 100), 500))
        offset = max(0, int(request.args.get("offset", 0) or 0))
    except (TypeError, ValueError):
        return error_response("limit and offset must be valid integers", status_code=400)

    clauses = ["1=1"]
    params = []
    if q:
        clauses.append("(rel_path LIKE ? OR codec LIKE ? OR container LIKE ? OR timecode LIKE ?)")
        pat = f"%{q}%"
        params.extend([pat, pat, pat, pat])
    if codec:
        clauses.append("LOWER(codec) = LOWER(?)")
        params.append(codec)
    if media_type:
        clauses.append("LOWER(media_type) = LOWER(?)")
        params.append(media_type)
    if tape_barcode:
        clauses.append("tape_barcode = ?")
        params.append(tape_barcode)
    if min_width is not None:
        clauses.append("width >= ?")
        params.append(min_width)
    if min_height is not None:
        clauses.append("height >= ?")
        params.append(min_height)
    if min_duration is not None:
        clauses.append("duration_sec >= ?")
        params.append(min_duration)
    if max_duration is not None:
        clauses.append("duration_sec <= ?")
        params.append(max_duration)

    where_sql = " AND ".join(clauses)
    conn = db._get_conn()
    cur = conn.cursor()
    total = cur.execute(f"SELECT COUNT(*) FROM media_assets WHERE {where_sql}", params).fetchone()[0]
    rows = cur.execute(
        f"SELECT * FROM media_assets WHERE {where_sql} ORDER BY indexed_at DESC, id DESC LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    assets = [dict(r) for r in rows]
    for a in assets:
        a["has_thumbnail"] = bool(a.get("thumbnail_relpath"))
        a["has_proxy"] = bool(a.get("proxy_relpath"))
    return success_response(data={"assets": assets, "total": total, "limit": limit, "offset": offset})


def _serve_asset_preview(asset_id: int, field: str):
    db = resolve_runtime_dep("db")
    indexer = _get_media_indexer()
    if not db or not indexer:
        return error_response("Media service unavailable", status_code=503)
    row = db._get_conn().execute(
        f"SELECT {field} FROM media_assets WHERE id = ?",
        (asset_id,),
    ).fetchone()
    if not row or not row[0]:
        return error_response("Preview not found", code="not_found", status_code=404)
    path, mime = indexer.resolve_cached_file(row[0])
    if not path or not mime:
        return error_response("Preview unavailable or invalid", code="not_found", status_code=404)
    resp = send_file(str(path), mimetype=mime, as_attachment=False)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, max-age=3600"
    return resp


@media_bp.route("/api/media/assets/<int:asset_id>/thumbnail", methods=["GET"])
@require_role("viewer")
def get_media_thumbnail(asset_id: int):
    """Serve an authenticated, path-confined offline media thumbnail."""
    return _serve_asset_preview(asset_id, "thumbnail_relpath")


@media_bp.route("/api/media/assets/<int:asset_id>/proxy", methods=["GET"])
@require_role("viewer")
def get_media_proxy(asset_id: int):
    """Serve an authenticated, path-confined offline media proxy preview."""
    return _serve_asset_preview(asset_id, "proxy_relpath")


@media_bp.route("/api/media/cache/stats", methods=["GET"])
@require_role("viewer")
def get_media_cache_stats():
    """Return offline media preview cache utilization statistics."""
    indexer = _get_media_indexer()
    if not indexer:
        return error_response("Media service unavailable", status_code=503)
    return success_response(data=indexer.get_cache_stats())


@media_bp.route("/api/media/cache/prune", methods=["POST"])
@require_role("admin")
def prune_media_cache():
    """Prune cached offline thumbnails and proxies to quota (admin only)."""
    indexer = _get_media_indexer()
    if not indexer:
        return error_response("Media service unavailable", status_code=503)
    data = request.get_json(silent=True) or {}
    max_bytes = data.get("max_bytes")
    if max_bytes is not None:
        try:
            max_bytes = int(max_bytes)
        except (TypeError, ValueError):
            return error_response("max_bytes must be a non-negative integer", status_code=400)
        if max_bytes < 0:
            return error_response("max_bytes must be a non-negative integer", status_code=400)
    return success_response(data=indexer.prune_cache(max_bytes=max_bytes), message="Media cache pruned")
