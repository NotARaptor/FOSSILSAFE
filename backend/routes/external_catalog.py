"""
External catalog backup API endpoints.
"""
from flask import Blueprint, request, current_app
from backend.utils.responses import success_response, error_response
from backend.utils.validation import validate_data_tape_eligibility
from backend.auth import require_role
from backend.external_catalog_backup import ExternalCatalogBackup
from backend.catalog_security import verify_catalog
import logging

logger = logging.getLogger(__name__)

external_catalog_bp = Blueprint('external_catalog', __name__)


@external_catalog_bp.route('/api/catalog/export', methods=['POST'])
@require_role('admin')
def export_catalog():
    """Export full catalog to external tape."""
    try:
        data = request.get_json() or {}
        tape_barcode = data.get('tape_barcode')
        
        if not tape_barcode:
            return error_response("tape_barcode is required", status_code=400)
        
        db = getattr(current_app, 'db', None)
        tape_controller = getattr(current_app, 'tape_controller', None)
        
        if not db or not tape_controller:
            return error_response("Services unavailable", status_code=503)

        eligible, err_msg = validate_data_tape_eligibility([tape_barcode], db=db, operation="catalog export")
        if not eligible:
            return error_response(err_msg, code="invalid_tape", status_code=400)

        backup_service = ExternalCatalogBackup(db, tape_controller)
        success, message = backup_service.write_catalog_to_tape(tape_barcode)
        
        if success:
            return success_response(message=message)
        else:
            return error_response(message, status_code=500)
        
    except Exception as e:
        logger.exception("Catalog export failed")
        return error_response(str(e))


@external_catalog_bp.route('/api/catalog/import', methods=['POST'])
@require_role('admin')
def import_external_catalog():
    """Import catalog from external tape."""
    try:
        data = request.get_json() or {}
        tape_barcode = data.get('tape_barcode')
        
        if not tape_barcode:
            return error_response("tape_barcode is required", status_code=400)
        
        db = getattr(current_app, 'db', None)
        tape_controller = getattr(current_app, 'tape_controller', None)
        
        if not db or not tape_controller:
            return error_response("Services unavailable", status_code=503)

        eligible, err_msg = validate_data_tape_eligibility([tape_barcode], db=db, operation="catalog import")
        if not eligible:
            return error_response(err_msg, code="invalid_tape", status_code=400)

        backup_service = ExternalCatalogBackup(db, tape_controller)
        restore_db = bool(data.get('restore_db', True))
        restore_config = bool(data.get('restore_config', True))
        restore_snapshots = bool(data.get('restore_snapshots', True))
        allow_untrusted = bool(data.get('allow_untrusted', False))
        
        # Read, verify, and restore DR artifacts (DB, config, snapshots) from tape
        success, message, catalog_data = backup_service.restore_from_external_catalog(
            tape_barcode,
            restore_db=restore_db,
            restore_config=restore_config,
            restore_snapshots=restore_snapshots,
            allow_untrusted=allow_untrusted,
        )
        if not success:
            return error_response(message, status_code=500)

        dr_summary = (catalog_data or {}).get('_dr_restore_summary') or {}
        if dr_summary.get('db_restored'):
            return success_response(
                message="Disaster recovery restore complete (database, config, and snapshots restored)",
                data={
                    'catalog_info': {
                        'backup_sets': len(catalog_data.get('backup_sets', [])),
                        'total_files': catalog_data.get('total_files', 0),
                        'export_date': catalog_data.get('export_date'),
                    },
                    'dr_restore': dr_summary,
                },
            )
        
        # Import JSON catalog if full DB file was not present/restored
        success, import_message = backup_service.import_external_catalog(catalog_data)
        if success:
            return success_response(message=import_message, data={
                'catalog_info': {
                    'backup_sets': len(catalog_data.get('backup_sets', [])),
                    'total_files': catalog_data.get('total_files', 0),
                    'export_date': catalog_data.get('export_date')
                },
                'dr_restore': dr_summary,
            })
        else:
            return error_response(import_message, status_code=500)
        
    except Exception as e:
        logger.exception("Catalog import failed")
        return error_response(str(e))


@external_catalog_bp.route('/api/catalog/import-file', methods=['POST'])
@require_role('admin')
def import_external_catalog_file():
    """Import an exported external catalog JSON payload."""
    try:
        payload = request.get_json() or {}
        catalog_data = payload.get('catalog') if isinstance(payload, dict) and 'catalog' in payload else payload
        if not isinstance(catalog_data, dict):
            return error_response("Catalog payload must be a JSON object", code="invalid_request", status_code=400)

        backup_sets = catalog_data.get('backup_sets')
        files = catalog_data.get('files')
        if not isinstance(backup_sets, list) and not isinstance(files, list):
            return error_response("Invalid catalog schema: expected 'backup_sets' or 'files' array", code="invalid_request", status_code=400)

        if 'security' in catalog_data and not payload.get('allow_untrusted', False):
            is_valid, verify_msg = verify_catalog(catalog_data)
            if not is_valid:
                return error_response(f"Catalog verification failed: {verify_msg}", code="untrusted_catalog", status_code=400)

        db = getattr(current_app, 'db', None)
        tape_controller = getattr(current_app, 'tape_controller', None)
        if not db:
            return error_response("Database unavailable", status_code=503)

        backup_service = ExternalCatalogBackup(db, tape_controller)
        success, import_message = backup_service.import_external_catalog(catalog_data)
        if not success:
            return error_response(import_message, status_code=400)

        total_files = catalog_data.get('total_files')
        if total_files is None:
            total_files = sum(len(bs.get('files', [])) for bs in (backup_sets or [])) if isinstance(backup_sets, list) else len(files or [])

        return success_response(
            message=import_message,
            data={
                'catalog_info': {
                    'backup_sets': len(backup_sets) if isinstance(backup_sets, list) else 0,
                    'total_files': total_files,
                    'export_date': catalog_data.get('export_date'),
                }
            },
        )
    except Exception as e:
        logger.exception("Catalog file import failed")
        return error_response(str(e), status_code=500)


@external_catalog_bp.route('/api/catalog/external-backups', methods=['GET'])
@require_role('viewer')
def list_external_backups():
    """List all external catalog backups."""
    try:
        db = getattr(current_app, 'db', None)
        if not db:
            return error_response("Database unavailable", status_code=503)
        
        backups = db.execute("""
            SELECT * FROM external_catalog_backups
            ORDER BY created_at DESC
            LIMIT 50
        """).fetchall()
        
        return success_response(data={'backups': [dict(b) for b in backups]})
        
    except Exception as e:
        logger.exception("Failed to list external backups")
        return error_response(str(e))
@external_catalog_bp.route('/api/catalog/sync', methods=['POST'])
@require_role('admin')
def sync_catalog():
    """Trigger manual cloud catalog synchronization."""
    try:
        db = getattr(current_app, 'db', None)
        tape_controller = getattr(current_app, 'tape_controller', None)
        
        if not db or not tape_controller:
            return error_response("Services unavailable", status_code=503)
            
        backup_service = ExternalCatalogBackup(db, tape_controller)
        success, message, results = backup_service.sync_without_tape()
        
        if success:
            return success_response(message=message, data={'results': results})
        else:
            return error_response(message, status_code=500)
            
    except Exception as e:
        logger.exception("Cloud sync failed")
        return error_response(str(e))
