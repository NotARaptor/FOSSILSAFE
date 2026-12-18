"""
Recovery API endpoints for catalog rebuild.
"""
from flask import Blueprint, request, current_app, g
from backend.utils.responses import success_response, error_response
from backend.utils.validation import is_cleaning_barcode, validate_data_tape_eligibility
from backend.auth import require_role
from backend.catalog_rebuild import CatalogRebuildEngine
import hashlib
import logging
import threading

logger = logging.getLogger(__name__)

recovery_bp = Blueprint('recovery', __name__)
_recovery_lock = threading.Lock()


def _current_session_binding():
    sess = getattr(g, 'session', None)
    if not sess:
        return None
    raw = f"{getattr(sess, 'user_id', '')}:{getattr(sess, 'token', '')}"
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _normalize_trusted_keys(raw) -> list:
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    if isinstance(raw, list):
        return [str(k).strip() for k in raw if isinstance(k, str) and k.strip()]
    return []


@recovery_bp.route('/api/recovery/scan-tape', methods=['POST'])
@require_role('admin')
def scan_tape():
    """Scan a single tape for catalog."""
    import time
    from backend.drive_reservations import drive_reservations
    owner_id = f"recovery_scan:{int(time.time() * 1000)}"
    reserved = False
    try:
        data = request.get_json() or {}
        tape_barcode = data.get('tape_barcode')
        
        if not tape_barcode:
            return error_response("tape_barcode is required", status_code=400)
        
        db = getattr(current_app, 'db', None)
        tape_controller = getattr(current_app, 'tape_controller', None)
        
        if not db or not tape_controller:
            return error_response("Services unavailable", status_code=503)

        eligible, err_msg = validate_data_tape_eligibility([tape_barcode], db=db, operation="catalog scan")
        if not eligible:
            return error_response(err_msg, code="invalid_tape", status_code=400)

        reserved, busy_reason = drive_reservations.acquire(0, "recovery_scan", owner_id, detail=tape_barcode)
        if not reserved:
            return error_response(busy_reason or "Drive 0 is busy", status_code=409)
        
        with _recovery_lock:
            rebuild_engine = CatalogRebuildEngine(
                db,
                tape_controller,
                trusted_public_keys=_normalize_trusted_keys(data.get('trusted_public_keys')),
            )
            current_app.rebuild_engine = rebuild_engine
            current_app.rebuild_engine_session = _current_session_binding()
            if hasattr(rebuild_engine, 'scan_tape_for_catalogs'):
                catalogs = rebuild_engine.scan_tape_for_catalogs(tape_barcode)
                if catalogs:
                    rebuild_engine.discovered_catalogs.extend(catalogs)
                if hasattr(rebuild_engine, '_refresh_discovery_token'):
                    rebuild_engine._refresh_discovery_token()
                catalog = catalogs[-1] if catalogs else None
            else:
                catalog = rebuild_engine.scan_tape_for_catalog(tape_barcode)
                catalogs = [catalog] if catalog else []
                if hasattr(rebuild_engine, '_refresh_discovery_token'):
                    rebuild_engine._refresh_discovery_token()

        if not catalog:
            return error_response(f"No catalog found on tape {tape_barcode}", status_code=404)

        trust_result = rebuild_engine.trust_results.get(tape_barcode, {})
        token_val = getattr(rebuild_engine, 'discovery_token', None)

        return success_response(data={
            'catalog': catalog,
            'catalogs': catalogs,
            'trust_level': trust_result.get('trust_level'),
            'verification_message': trust_result.get('message'),
            **({'discovery_token': token_val} if isinstance(token_val, str) and token_val else {}),
        })
        
    except Exception as e:
        logger.exception("Tape scan failed")
        return error_response(str(e))
    finally:
        if reserved:
            drive_reservations.release(0, owner_id)


@recovery_bp.route('/api/recovery/rebuild', methods=['POST'])
@require_role('admin')
def start_rebuild():
    """Start full catalog rebuild from multiple tapes."""
    import time
    from backend.drive_reservations import drive_reservations
    owner_id = f"recovery_rebuild:{int(time.time() * 1000)}"
    reserved = False
    try:
        data = request.get_json() or {}
        tape_barcodes = data.get('tape_barcodes', [])
        scan_all = data.get('scan_all', False)
        
        db = getattr(current_app, 'db', None)
        tape_controller = getattr(current_app, 'tape_controller', None)
        
        if not db or not tape_controller:
            return error_response("Services unavailable", status_code=503)

        reserved, busy_reason = drive_reservations.acquire(0, "recovery_rebuild", owner_id)
        if not reserved:
            return error_response(busy_reason or "Drive 0 is busy", status_code=409)
        
        # If scan_all, get all eligible data tapes from library
        if scan_all:
            inventory = tape_controller.inventory()
            tape_barcodes = [
                t.get('barcode')
                for t in inventory
                if t.get('barcode')
                and not t.get('is_placeholder')
                and not t.get('is_cleaning_tape')
                and not is_cleaning_barcode(t.get('barcode'))
            ]
        
        if not tape_barcodes:
            return error_response("No eligible data tapes specified or found in library", status_code=400)

        eligible, err_msg = validate_data_tape_eligibility(tape_barcodes, db=db, operation="catalog rebuild")
        if not eligible:
            return error_response(err_msg, code="invalid_tape", status_code=400)
        
        with _recovery_lock:
            rebuild_engine = CatalogRebuildEngine(
                db,
                tape_controller,
                trusted_public_keys=_normalize_trusted_keys(data.get('trusted_public_keys')),
            )
            current_app.rebuild_engine = rebuild_engine
            current_app.rebuild_engine_session = _current_session_binding()
            summary = rebuild_engine.rebuild_from_tapes(tape_barcodes)
            if isinstance(summary, dict) and 'discovery_token' not in summary:
                token_val = getattr(rebuild_engine, 'discovery_token', None)
                if isinstance(token_val, str) and token_val:
                    summary = {**summary, 'discovery_token': token_val}
        
        return success_response(data=summary, message="Catalog rebuild complete")
        
    except Exception as e:
        logger.exception("Catalog rebuild failed")
        return error_response(str(e))
    finally:
        if reserved:
            drive_reservations.release(0, owner_id)


@recovery_bp.route('/api/recovery/import', methods=['POST'])
@require_role('admin')
def import_catalog():
    """Import discovered catalogs to database."""
    try:
        db = getattr(current_app, 'db', None)
        tape_controller = getattr(current_app, 'tape_controller', None)
        
        if not db or not tape_controller:
            return error_response("Services unavailable", status_code=503)

        data = request.get_json(silent=True) or {}
        discovery_token = data.get('discovery_token')
        if not isinstance(discovery_token, str) or not discovery_token.strip():
            return error_response(
                "discovery_token is required; scan or rebuild catalogs before importing",
                code="missing_discovery_token",
                status_code=400,
            )
        discovery_token = discovery_token.strip()

        with _recovery_lock:
            rebuild_engine = getattr(current_app, 'rebuild_engine', None)
            if not rebuild_engine or not rebuild_engine.discovered_catalogs:
                return error_response("No catalogs to import. Run rebuild first.", status_code=400)

            staged_session = getattr(current_app, 'rebuild_engine_session', None)
            current_session = _current_session_binding()
            if staged_session is not None and current_session != staged_session:
                return error_response(
                    "Staged catalog discovery belongs to another session; re-scan before importing",
                    code="stale_or_cross_session_discovery",
                    status_code=409,
                )

            try:
                files_imported = rebuild_engine.import_to_database(discovery_token=discovery_token)
            except ValueError as ve:
                return error_response(str(ve), code="stale_discovery_token", status_code=409)

            raw_stats = getattr(rebuild_engine, 'last_import_stats', None)
            stats = dict(raw_stats) if isinstance(raw_stats, dict) else {}

        if files_imported == 0 and (stats.get('rejected', 0) > 0 or stats.get('incomplete', 0) > 0):
            return error_response(
                "No catalogs could be imported because discovered runs were rejected or incomplete",
                code="catalog_import_rejected",
                status_code=409,
            )

        return success_response(
            data={'files_imported': files_imported, **stats},
            message=f"Imported {files_imported} files",
        )
        
    except Exception as e:
        logger.exception("Catalog import failed")
        return error_response(str(e))

@recovery_bp.route('/api/recovery/emergency-dump', methods=['POST'])
@require_role('admin')
def emergency_dump():
    """Start an emergency tape dump (tar extraction)."""
    job_service = getattr(current_app, 'job_service', None)
    tape_controller = getattr(current_app, 'tape_controller', None)
    
    if not job_service or not tape_controller:
        return error_response("Services unavailable", status_code=503)

    try:
        data = request.get_json() or {}
        barcode = data.get('barcode') or data.get('tape_barcode')
        destination = data.get('destination') or data.get('destination_path')
        drive = int(data.get('drive', 0))
        
        if not barcode or not destination:
            return error_response("Barcode and destination path required", status_code=400)

        import os
        from pathlib import Path
        try:
            dest_str = str(Path(destination).resolve())
            blocked_prefixes = (
                '/etc', '/bin', '/sbin', '/usr/bin', '/usr/sbin',
                '/var/lib/fossilsafe', '/opt/fossilsafe', '/boot', '/proc', '/sys', '/dev', '/root',
                '/private/etc', '/private/var'
            )
            internal_restore_root = '/var/lib/fossilsafe/restore'
            is_internal_restore = (
                dest_str == internal_restore_root or dest_str.startswith(internal_restore_root + os.sep)
            )
            if dest_str == '/':
                return error_response("Dump to root directory is not allowed", code="forbidden", status_code=403)
            if not is_internal_restore:
                for blocked in blocked_prefixes:
                    if dest_str == blocked or dest_str.startswith(blocked + os.sep):
                        return error_response(
                            f"Dump to system directory {blocked} is not allowed",
                            code="forbidden",
                            status_code=403
                        )
        except Exception as exc:
            return error_response(f"Invalid destination path: {exc}", status_code=400)

        db = getattr(current_app, 'db', None)
        eligible, err_msg = validate_data_tape_eligibility([barcode], db=db, operation="emergency dump")
        if not eligible:
            return error_response(err_msg, code="invalid_tape", status_code=400)

        import time
        from backend.drive_reservations import drive_reservations
        owner_id = f"emergency_dump:{drive}:{int(time.time() * 1000)}"
        acquired, busy_reason = drive_reservations.acquire(drive, "emergency_dump", owner_id, detail=barcode)
        if not acquired:
            return error_response(busy_reason or f"Drive {drive} is busy", status_code=409)

        try:
            job_id = job_service.create_internal_job(
                f"Emergency Dump {barcode}", 
                "tape_restore", 
                [barcode], 
                drive=drive
            )
        except Exception:
            drive_reservations.release(drive, owner_id)
            raise
        
        def _do_dump():
            try:
                job_service.update_job_with_log(job_id, "running", f"Dumping {barcode} to {destination}")
                tape_controller.dump_tape(barcode, destination_path=destination, drive=drive)
                job_service.update_job_with_log(job_id, "completed", "Dump complete", "success")
            except Exception as e:
                job_service.update_job_with_log(job_id, "error", f"Dump failed: {e}", "error")
            finally:
                drive_reservations.release(drive, owner_id)
                job_service.cleanup_job_flag(job_id)

        import threading
        threading.Thread(target=_do_dump, daemon=True).start()
        
        return success_response(data={'job_id': job_id})
        
    except Exception as e:
        return error_response(str(e))


@recovery_bp.route('/api/recovery/status', methods=['GET'])
@require_role('viewer')
def get_status():
    """Get current rebuild status."""
    try:
        rebuild_engine = getattr(current_app, 'rebuild_engine', None)
        
        if not rebuild_engine:
            return success_response(data={'status': 'idle'})
        
        return success_response(data={
            'status': 'ready',
            'catalogs_discovered': len(rebuild_engine.discovered_catalogs),
            'trust_results': rebuild_engine.trust_results
        })
        
    except Exception as e:
        logger.exception("Status check failed")
        return error_response(str(e))
