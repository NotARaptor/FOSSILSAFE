from flask import Blueprint, jsonify, current_app, request
from backend.auth import require_auth, require_role, require_admin
from backend.utils.responses import success_response, error_response
import json

backup_sets_bp = Blueprint('backup_sets', __name__, url_prefix='/api/backup-sets')

@backup_sets_bp.route('', methods=['GET'])
@require_auth
@require_role('viewer')
def list_backup_sets():
    """List all logical backup sets."""
    try:
        db = current_app.db
        backup_sets = db.get_backup_sets()
        return success_response(data={'backup_sets': backup_sets})
    except Exception as e:
        return error_response(str(e), code="db_error", status_code=500)

@backup_sets_bp.route('/<backup_set_id>', methods=['GET'])
@require_auth
@require_role('viewer')
def get_backup_set_details(backup_set_id):
    """Get details for a specific backup set."""
    try:
        db = current_app.db
        backup_set = db.get_backup_set(backup_set_id)
        if not backup_set:
            return error_response("Backup set not found", code="not_found", status_code=404)
        
        snapshots = db.get_backup_snapshots(backup_set_id)
        return success_response(data={
            'backup_set': backup_set,
            'snapshots': snapshots
        })
    except Exception as e:
        return error_response(str(e), code="db_error", status_code=500)

@backup_sets_bp.route('/<backup_set_id>/graph', methods=['GET'])
@require_auth
@require_role('viewer')
def get_backup_set_graph(backup_set_id):
    """Generate topology graph data for a backup set."""
    try:
        db = current_app.db
        backup_set = db.get_backup_set(backup_set_id)
        if not backup_set:
            return error_response("Backup set not found", code="not_found", status_code=404)
        
        snapshots = db.get_backup_snapshots(backup_set_id)
        
        nodes = []
        edges = []
        
        # Root node
        root_id = f"set_{backup_set_id}"
        nodes.append({
            "id": root_id,
            "type": "set",
            "label": f"Set: {backup_set_id}",
            "data": backup_set
        })
        
        tapes_added = set()
        
        for snap in snapshots:
            snap_id = f"snap_{snap['id']}"
            nodes.append({
                "id": snap_id,
                "type": "snapshot",
                "label": snap['created_at'][:10], # Just the date
                "data": snap
            })
            
            # Link snapshot to set
            edges.append({
                "id": f"e_{root_id}_{snap_id}",
                "source": root_id,
                "target": snap_id,
                "label": "snapshot"
            })
            
            # Tapes for this snapshot
            tape_map = snap.get('tape_map', {})
            for barcode in tape_map.keys():
                tape_id = f"tape_{barcode}"
                if barcode not in tapes_added:
                    # Fetch tape details for health/trust
                    tape = db.get_tape(barcode)
                    trust = "unknown"
                    if tape:
                        trust_status = (tape.get('trust_status') or '').lower()
                        if trust_status in ('untrusted', 'partial'):
                            trust = trust_status
                        elif tape.get('ltfs_verified_at') or trust_status in ('verified', 'trusted'):
                            trust = "verified"
                        elif tape.get('status') in ('available', 'full', 'in_use'):
                            trust = "online"
                    
                    nodes.append({
                        "id": tape_id,
                        "type": "tape",
                        "label": barcode,
                        "trust": trust,
                        "data": tape
                    })
                    tapes_added.add(barcode)
                
                # Link tape to snapshot
                edges.append({
                    "id": f"e_{snap_id}_{tape_id}",
                    "source": snap_id,
                    "target": tape_id,
                    "label": "stored on"
                })
        
        return success_response(data={'graph': {
                'nodes': nodes,
                'edges': edges
            }})
    except Exception as e:
        current_app.logger.exception("Graph generation failed")
        return error_response(str(e), code="graph_error", status_code=500)


@backup_sets_bp.route('/<backup_set_id>/tree', methods=['GET'])
@require_auth
@require_role('viewer')
def get_backup_set_tree(backup_set_id):
    """Reconstruct a point-in-time directory listing across full + incremental snapshots."""
    import os
    try:
        db = current_app.db
        backup_set = db.get_backup_set(backup_set_id)
        if not backup_set:
            return error_response("Backup set not found", code="not_found", status_code=404)

        snapshots = sorted(
            db.get_backup_snapshots(backup_set_id) or [],
            key=lambda s: (s.get('created_at') or '', s.get('id') or 0),
        )
        if not snapshots:
            return success_response(data={'path': '', 'snapshot_id': None, 'directories': [], 'files': []})

        req_snap = request.args.get('snapshot_id')
        target_idx = len(snapshots) - 1
        if req_snap is not None and str(req_snap).strip() != '':
            found = False
            for idx, snap in enumerate(snapshots):
                if str(snap.get('id')) == str(req_snap).strip():
                    target_idx = idx
                    found = True
                    break
            if not found:
                return error_response("Snapshot not found in backup set", code="not_found", status_code=404)

        chain = snapshots[:target_idx + 1]
        # Start from the latest full snapshot in chain (if any)
        def _snap_mode(snap_row):
            m = snap_row.get('backup_mode')
            if m:
                return str(m).lower()
            mp = snap_row.get('manifest_path')
            if mp and os.path.exists(mp):
                try:
                    with open(mp, 'r', encoding='utf-8') as fh:
                        return str(json.load(fh).get('backup_mode') or 'full').lower()
                except Exception:
                    return 'full'
            return 'full'

        start_idx = 0
        for idx in range(len(chain) - 1, -1, -1):
            if _snap_mode(chain[idx]) == 'full':
                start_idx = idx
                break
        active_chain = chain[start_idx:]

        state: dict = {}
        for snap in active_chain:
            manifest_path = snap.get('manifest_path')
            entries = None
            if manifest_path and os.path.exists(manifest_path):
                try:
                    with open(manifest_path, 'r', encoding='utf-8') as handle:
                        manifest = json.load(handle)
                    entries = manifest.get('files') or []
                    for deleted in manifest.get('deleted_files') or []:
                        state.pop(str(deleted).replace('\\', '/').lstrip('/'), None)
                except Exception:
                    entries = None
            if entries is None and snap.get('job_id') and hasattr(db, 'get_files_by_job'):
                entries = db.get_files_by_job(snap['job_id']) or []
            for entry in entries or []:
                rel = str(entry.get('path') or entry.get('file_path') or '').replace('\\', '/').lstrip('/')
                if not rel:
                    continue
                if entry.get('deleted'):
                    state.pop(rel, None)
                    continue
                state[rel] = {
                    'path': rel,
                    'size': int(entry.get('size') or entry.get('file_size') or 0),
                    'checksum': entry.get('checksum') or '',
                    'snapshot_id': snap.get('id'),
                }

        req_path = (request.args.get('path') or '').replace('\\', '/').strip('/')
        if '..' in [p for p in req_path.split('/') if p]:
            return error_response("Invalid path", code="invalid_path", status_code=400)
        prefix = f"{req_path}/" if req_path else ""

        directories = set()
        files = []
        for rel, meta in sorted(state.items()):
            if prefix and not rel.startswith(prefix):
                continue
            remainder = rel[len(prefix):] if prefix else rel
            if not remainder:
                continue
            if '/' in remainder:
                directories.add(remainder.split('/', 1)[0])
            else:
                files.append({
                    'name': remainder,
                    'path': rel,
                    'size': meta['size'],
                    'checksum': meta['checksum'],
                    'snapshot_id': meta['snapshot_id'],
                })

        return success_response(data={
            'path': req_path,
            'snapshot_id': active_chain[-1].get('id'),
            'directories': sorted(directories),
            'files': files,
        })
    except Exception as e:
        current_app.logger.exception("Tree generation failed")
        return error_response(str(e), code="tree_error", status_code=500)
