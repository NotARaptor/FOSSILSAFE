from flask import Blueprint, current_app, jsonify, request
from backend.auth import require_role
from backend.routes._deps import resolve_main_attr, resolve_runtime_dep
from backend.version import appliance_version
from backend.utils.validation import is_cleaning_barcode
import os
import time

# Track application start time for uptime calculation
_start_time = time.time()

system_bp = Blueprint('system', __name__)

def _get_uptime():
    """Return application uptime in seconds."""
    return time.time() - _start_time

@system_bp.route('/api/system/info')
@require_role('viewer')
def get_system_info():
    """Get general system info"""
    avail = resolve_runtime_dep('hardware_availability') or {}
    tape_controller = resolve_runtime_dep('tape_controller')
    return jsonify({
        'version': appliance_version(),
        'hostname': os.uname().nodename,
        'uptime': _get_uptime(),
        'load_avg': os.getloadavg(),
        'hardware_available': bool(avail.get('hardware_available', bool(tape_controller))),
        'hardware_reason': avail.get('hardware_reason'),
    })


@system_bp.route('/api/system/mounts')
@require_role('viewer')
def get_system_mounts():
    """List managed mount points under /mnt/fossilsafe and /mnt/ltfs."""
    mounts = []
    roots = [
        ('nfs', '/mnt/fossilsafe/nfs'),
        ('smb', '/mnt/fossilsafe/smb'),
        ('external', '/mnt/fossilsafe/external'),
        ('ltfs', '/mnt/ltfs'),
    ]
    for mount_type, base in roots:
        if os.path.isdir(base):
            try:
                for entry in sorted(os.listdir(base)):
                    full_path = os.path.join(base, entry)
                    if os.path.ismount(full_path):
                        mounts.append({
                            'id': f'{mount_type}:{entry}',
                            'name': entry,
                            'path': full_path,
                            'type': mount_type,
                        })
            except OSError:
                pass
    return jsonify({'success': True, 'mounts': mounts})

@system_bp.route('/api/system/libraries')
@require_role('viewer')
def list_libraries():
    """List all configured tape libraries."""
    library_manager = resolve_runtime_dep('library_manager')
    
    if not library_manager:
        # Fallback for single library mode
        tape_controller = resolve_runtime_dep('tape_controller')
        if tape_controller:
             return jsonify({
                 'success': True, 
                 'data': [{'id': 'default', 'display_name': 'Default Library', 'is_default': True}]
             })
        return jsonify({'success': True, 'data': []})
        
    libraries = []
    for lib_id, controller in library_manager.controllers.items():
        libraries.append({
            'id': lib_id,
            'display_name': f"Library {lib_id}", # Or check config for custom name
            'is_default': lib_id == library_manager.default_library_id
        })
        
    return jsonify({'success': True, 'data': sorted(libraries, key=lambda x: x['id'])})

@system_bp.route('/api/system/ssh-key')
@require_role('viewer')
def get_ssh_public_key():
    """Get appliance public SSH key"""
    from backend.sources.ssh_source import SSHSource
    key = SSHSource.get_public_key()
    return jsonify({'success': True, 'public_key': key})

@system_bp.route('/api/system/stats')
@require_role('viewer')
def get_system_stats():
    """Get real-time system resource usage."""
    db = resolve_runtime_dep('db')
    tape_controller = resolve_runtime_dep('tape_controller')
    log_info = resolve_main_attr('log_info')
    log_error = resolve_main_attr('log_error')
    
    # Initialize defaults
    cpu_percent = 0.0
    ram_percent = 0.0
    cache_disk_percent = 0.0
    total_capacity = 0
    used_capacity = 0
    tapes_online = 0
    total_slots = 0
    mailslot_enabled = False
    mailslot_count = 0
    hardware_locked = False

    # Force fallback for stability debugging
    # try:
    #     import psutil
    #     current_app.log_info("Using psutil", "system")
    #     cpu_percent = psutil.cpu_percent(interval=None)
    #     mem = psutil.virtual_memory()
    #     ram_percent = mem.percent
    #     
    #     data_dir = '/var/lib/fossilsafe'
    #     if not os.path.exists(data_dir):
    #         data_dir = '/tmp'
    #         
    #     disk = psutil.disk_usage(data_dir)
    #     cache_disk_percent = disk.percent
    # except ImportError:
    
    # Fallback if psutil not installed
    try:
        load = os.getloadavg()
        # approximations
        cpu_percent = (load[0] / os.cpu_count()) * 100 if os.cpu_count() else 0
    except:
        pass

    # RAM fallback via /proc/meminfo
    try:
        with open('/proc/meminfo', 'r') as f:
            meminfo = {}
            for line in f:
                parts = line.split(':')
                if len(parts) == 2:
                    key = parts[0].strip()
                    val = parts[1].strip().split()[0]  # value in kB
                    meminfo[key] = int(val)
            mem_total = meminfo.get('MemTotal', 0)
            mem_available = meminfo.get('MemAvailable', 0)
            if mem_total > 0:
                ram_percent = ((mem_total - mem_available) / mem_total) * 100
    except:
        pass
        
    # Disk fallback
    try:
        import shutil
        total, used, free = shutil.disk_usage('/')
        cache_disk_percent = (used / total) * 100
    except:
        pass

    # Get Tape Stats
    lib_info = None
    if tape_controller:
        try:
            # We can get slots from controller or DB
            # Use DB inventory if available as it's faster
            if db:
                raw_tapes = db.get_tape_inventory()
                non_placeholder_tapes = [
                    t for t in raw_tapes
                    if not t.get('is_placeholder') and str(t.get('barcode') or '').strip()
                ]
                tapes_online = len([t for t in non_placeholder_tapes if t.get('status') not in ('offline', 'empty')])
                total_slots = len(non_placeholder_tapes)

                data_tapes = [
                    t for t in non_placeholder_tapes
                    if not t.get('is_cleaning_tape') and not is_cleaning_barcode(t.get('barcode'))
                ]
                total_capacity = sum(t.get('capacity_bytes', 0) for t in data_tapes)
                used_capacity = sum(t.get('used_bytes', 0) for t in data_tapes)
                
                # Check for active hardware-locking jobs or drive reservations
                from backend.drive_reservations import drive_reservations
                active_jobs = db.get_active_jobs()
                active_restores = db.get_active_restore_jobs() if hasattr(db, 'get_active_restore_jobs') else []
                _hw_types = (
                    'backup', 'archive', 'restore', 'verification', 'verify',
                    'tape_wipe', 'tape_format', 'tape_move', 'tape_import',
                    'tape_export', 'reclaim', 'drive_clean', 'health_check',
                )
                lib_id = getattr(tape_controller, 'library_id', None) or 'default'
                hardware_locked = (
                    drive_reservations.is_any_reserved(library_id=lib_id)
                    or bool(active_restores)
                    or any(j.get('job_type') in _hw_types for j in active_jobs)
                )
            
            # Get Library Info for precise slot count and drive-only flag
            if hasattr(tape_controller, 'get_library_info'):
                if db and hardware_locked:
                    cached_info = getattr(tape_controller, '_library_info_cache', None)
                    if cached_info is not None:
                        lib_info = cached_info
                else:
                    lib_info = tape_controller.get_library_info()
                if isinstance(lib_info, dict):
                    total_slots = lib_info.get('slots', total_slots)
                    mailslot_enabled = lib_info.get('mailslot_enabled', False)
                    mailslot_count = lib_info.get('mailslot_count', 0)
                
        except Exception as e:
            if log_error:
                log_error(f"Error getting tape stats: {e}", "system")

    return jsonify({
        'success': True,
        'data': {
            'cpu_percent': round(cpu_percent, 1),
            'ram_percent': round(ram_percent, 1),
            'cache_disk_percent': round(cache_disk_percent, 1),
            'total_capacity_bytes': total_capacity,
            'used_capacity_bytes': used_capacity,
            'tapes_online': tapes_online,
            'total_slots': total_slots,
            'mailslot_enabled': mailslot_enabled,
            'mailslot_count': mailslot_count,
            'library_info': lib_info,
        }
    })


@system_bp.route('/api/system/mailslots', methods=['GET'])
@require_role('admin')
def get_mailslots_config():
    """Get mail slot configuration preferences."""
    from backend.config_store import get_mail_slot_preferences
    return jsonify({
        'success': True,
        'data': get_mail_slot_preferences()
    })


@system_bp.route('/api/system/mailslots', methods=['POST'])
@require_role('admin')
def update_mailslots_config():
    """Update mail slot configuration preferences."""
    from flask import request
    from backend.config_store import update_config
    
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data:
        return jsonify({'success': False, 'error': 'Mail slot configuration must be a non-empty JSON object'}), 400
        
    # We expect a subset of the preferences dict
    # We wrap it in the 'tape' key for config_store compatibility
    update_payload = {"tape": {"mail_slots": data}}
    
    try:
        update_config(update_payload)
        return jsonify({'success': True, 'message': 'Mail slot configuration updated'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@system_bp.route('/api/system/metrics/prometheus')
@require_role('viewer')
def get_prometheus_metrics():
    """Get system metrics in Prometheus format."""
    from flask import Response
    
    # Check if metrics service is available
    metrics_service = resolve_runtime_dep('metrics_service')
    log_error = resolve_main_attr('log_error')
    if not metrics_service:
        return Response(
            "# Metrics service unavailable", 
            mimetype='text/plain', 
            status=503
        )
        
    try:
        metrics_data = metrics_service.get_prometheus_metrics()
        return Response(metrics_data, mimetype='text/plain')
    except Exception as e:
        if log_error:
            log_error(f"Error generating metrics: {e}", "system")
        return Response(
            f"# Error generating metrics: {str(e)}", 
            mimetype='text/plain', 
            status=500
        )

# Streaming Pipeline Endpoints
@system_bp.route('/api/system/streaming', methods=['GET'])
@require_role('admin')
def get_streaming_config():
    """Get streaming pipeline configuration."""
    from backend.streaming_pipeline import get_streaming_config
    
    db = resolve_runtime_dep('db')
    if not db:
        return jsonify({'success': False, 'error': 'Database unavailable'}), 503
    config = get_streaming_config(db)
    return jsonify({'success': True, 'data': config.__dict__})

@system_bp.route('/api/system/streaming', methods=['POST'])
@require_role('admin')
def update_streaming_config():
    """Update streaming pipeline configuration."""
    data = request.get_json(silent=True)
    if data is None:
        data = {}
    elif not isinstance(data, dict):
        return jsonify({'success': False, 'error': 'JSON body must be an object'}), 400
    db = resolve_runtime_dep('db')
    if not db:
        return jsonify({'success': False, 'error': 'Database unavailable'}), 503
    
    try:
        if 'enabled' in data:
            db.set_setting('streaming_backup_enabled', str(data['enabled']).lower())
            
        if 'max_queue_size_gb' in data:
             db.set_setting('streaming_max_queue_gb', str(data['max_queue_size_gb']))
             
        if 'max_queue_files' in data:
            db.set_setting('streaming_max_queue_files', str(data['max_queue_files']))
            
        if 'producer_threads' in data:
            db.set_setting('streaming_producer_threads', str(data['producer_threads']))
            
        return jsonify({'success': True, 'message': 'Streaming configuration updated'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@system_bp.route('/api/system/health/drives')
@require_role('viewer')
def get_drives_health():
    """Get predictive health scores for all tape drives."""
    health_service = resolve_runtime_dep('health_service')
    tape_controller = resolve_runtime_dep('tape_controller')
    db = resolve_runtime_dep('db')
    
    if not health_service or not tape_controller:
        return jsonify({'success': False, 'error': 'Health service unavailable'}), 503
        
    try:
        # Check for active hardware-locking jobs
        active_jobs = db.get_active_jobs() if db else []
        hardware_locked = any(j.get('job_type') in ('tape_wipe', 'tape_format') for j in active_jobs)
        if hardware_locked:
            return jsonify({'success': True, 'data': {}})
            
        # Map configured drives by index ('0', '1', ...) while preserving device_path and 30d window
        raw_devices = getattr(tape_controller, 'drive_devices', {})
        if isinstance(raw_devices, dict):
            drive_items = list(raw_devices.items())
        else:
            drive_items = [(str(i), p) for i, p in enumerate(raw_devices or [])]
        drive_paths = [path for _, path in drive_items]
        health_list = health_service.get_all_drives_health(drive_paths)
        mapped_health = {}
        for idx, ((dev_key, dev_path), entry) in enumerate(zip(drive_items, health_list)):
            normalized = dict(entry)
            normalized['drive_id'] = str(idx)
            normalized['device_path'] = dev_path
            mapped_health[str(idx)] = normalized

        return jsonify({
            'success': True,
            'data': mapped_health,
            'drives': list(mapped_health.values()),
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@system_bp.route('/api/stats/dashboard')
@require_role('viewer')
def api_get_dashboard_stats():
    """Get aggregated dashboard statistics."""
    db = resolve_runtime_dep('db')
    make_error = resolve_main_attr('_make_error_response')
    log_error = resolve_main_attr('log_error')
    try:
        stats = db.get_dashboard_stats()
        return jsonify({'success': True, 'stats': stats})
    except Exception as e:
        log_error(f"Failed to get dashboard stats: {e}", 'system')
        return make_error("stats_error", str(e), 500)


@system_bp.route('/api/drive/health')
@require_role('viewer')
def get_drive_health():
    """Get drive health status including cleaning requirements without disrupting active jobs."""
    db = resolve_runtime_dep('db')
    tape_controller = resolve_runtime_dep('tape_controller')
    make_error = resolve_main_attr('_make_error_response')
    log_info = resolve_main_attr('log_info')
    try:
        from backend.drive_reservations import drive_reservations
        drive_id = request.args.get('drive')
        lib_id = getattr(tape_controller, 'library_id', None) or 'default'

        active_jobs = db.get_active_jobs() if db else []
        active_restores = db.get_active_restore_jobs() if (db and hasattr(db, 'get_active_restore_jobs')) else []
        exclusive_hw_types = ('tape_wipe', 'tape_format')
        hw_job_types = (
            'backup', 'archive', 'restore', 'verification', 'verify',
            'tape_wipe', 'tape_format', 'tape_move', 'tape_import',
            'tape_export', 'reclaim', 'drive_clean', 'health_check',
        )
        reservations = drive_reservations.list_reservations(library_id=lib_id)
        controller_busy = bool(
            tape_controller
            and hasattr(tape_controller, 'is_busy')
            and tape_controller.is_busy() is True
        )
        bus_busy = (
            bool(reservations)
            or bool(active_restores)
            or controller_busy
            or any(
                (j.get('job_type') in exclusive_hw_types)
                or (
                    j.get('job_type') in hw_job_types
                    and str(j.get('status') or '').lower() in ('running', 'initializing', 'verifying', 'cancelling', 'cancel_requested')
                )
                for j in active_jobs
            )
        )
        if bus_busy:
            drive_count = len(getattr(tape_controller, 'drive_devices', [0])) if tape_controller else 1
            if drive_id is not None:
                idx = int(drive_id)
                res = reservations.get(idx)
                return jsonify({
                    'success': True,
                    'health': {
                        'status': 'busy',
                        'message': 'Operation in progress',
                        'active_operation': res.get('owner_type') if res else None,
                    },
                })
            busy_drives = []
            for i in range(drive_count):
                res = reservations.get(i)
                op_label = str(res.get('owner_type') or '') if res else ''
                current_tape = str(res.get('detail') or '') if res and res.get('detail') else None
                if not op_label and active_restores:
                    op_label = 'restore'
                elif not op_label:
                    for j in active_jobs:
                        if j.get('job_type') in hw_job_types and str(j.get('status') or '').lower() in ('running', 'initializing', 'verifying'):
                            op_label = str(j.get('job_type') or 'busy')
                            tapes_list = j.get('tapes') or []
                            if not current_tape and tapes_list:
                                current_tape = str(tapes_list[0])
                            break
                busy_drives.append({
                    'id': i,
                    'type': 'LTO',
                    'status': 'busy',
                    'active_operation': op_label or 'busy',
                    'current_tape': current_tape,
                    'cleaning_needed': False,
                    'health': {'status': 'busy', 'message': 'Operation in progress'},
                })
            return jsonify({'success': True, 'data': {'drives': busy_drives}, 'drives': busy_drives})

        from backend.drive_maintenance import DriveMaintenanceManager
        settings = db.get_settings() if db else {}
        maintenance_config = settings.get('maintenance', {}) if isinstance(settings, dict) else {}

        # Reuse manager across requests so DriveMaintenanceManager._health_cache avoids hammering mt status.
        manager = getattr(current_app, '_drive_maintenance_manager', None)
        if manager is None or getattr(manager, 'tape_controller', None) is not tape_controller or getattr(manager, 'db', None) is not db:
            manager = DriveMaintenanceManager(
                tape_controller,
                config=maintenance_config,
                log_callback=lambda msg, lvl: log_info(msg, lvl),
                db=db,
            )
            try:
                setattr(current_app, '_drive_maintenance_manager', manager)
            except Exception:
                pass

        if drive_id is not None:
            drive_idx = int(drive_id)
            health = manager.get_drive_health(drive_idx)
            cleaning_tapes = manager.get_cleaning_tape_usage()
            return jsonify({
                'success': True,
                'health': {
                    'cleaning_required': health.cleaning_required,
                    'cleaning_suggested': health.cleaning_suggested,
                    'last_cleaned': health.last_cleaned.isoformat() if health.last_cleaned else None,
                    'cleaning_cycles': health.cleaning_cycles,
                    'head_hours': health.head_hours,
                    'error_rate': health.error_rate,
                    'last_check': health.last_check.isoformat() if health.last_check else None,
                    'cleaning_tapes': cleaning_tapes,
                },
            })
        else:
            drives = []
            cleaning_tapes = manager.get_cleaning_tape_usage()
            if tape_controller:
                drive_count = len(getattr(tape_controller, 'drive_devices', [0]))
                for i in range(drive_count):
                    health = manager.get_drive_health(i)
                    status = "idle"
                    current_tape = None
                    try:
                        info = tape_controller.get_drive_status(i)
                        status = info.get('status', 'idle')
                        current_tape = info.get('current_tape')
                    except Exception:
                        pass

                    drives.append({
                        'id': i,
                        'type': 'LTO',
                        'status': status,
                        'current_tape': current_tape,
                        'cleaning_needed': health.cleaning_required,
                        'health': {
                            'cleaning_required': health.cleaning_required,
                            'cleaning_suggested': health.cleaning_suggested,
                            'last_cleaned': health.last_cleaned.isoformat() if health.last_cleaned else None,
                            'cleaning_cycles': health.cleaning_cycles,
                            'head_hours': health.head_hours,
                            'error_rate': health.error_rate,
                        },
                    })

            return jsonify({
                'success': True,
                'data': {'drives': drives, 'cleaning_tapes': cleaning_tapes},
                'drives': drives,
                'cleaning_tapes': cleaning_tapes,
            })
    except Exception as e:
        current_app.logger.exception("Failed to get drive health")
        return make_error("drive_error", str(e), 500)


@system_bp.route('/api/drive/clean', methods=['POST'])
@require_role('operator')
def trigger_drive_cleaning():
    """Trigger drive cleaning operation."""
    db = resolve_runtime_dep('db')
    tape_controller = resolve_runtime_dep('tape_controller')
    make_error = resolve_main_attr('_make_error_response')
    log_info = resolve_main_attr('log_info')
    try:
        payload = request.get_json(silent=True) or {}
        raw_drive = payload.get('drive_id') if payload.get('drive_id') is not None else payload.get('drive', 0)
        drive = int(raw_drive)
        force = payload.get('force', False)

        from backend.drive_reservations import drive_reservations
        owner_id = f"clean:{drive}:{int(time.time() * 1000)}"
        acquired, busy_reason = drive_reservations.acquire(drive, "drive_clean", owner_id)
        if not acquired:
            return make_error("drive_busy", busy_reason or f"Drive {drive} is busy", 409)

        from backend.drive_maintenance import DriveMaintenanceManager
        settings = db.get_settings()
        maintenance_config = settings.get('maintenance', {})

        manager = DriveMaintenanceManager(
            tape_controller,
            config=maintenance_config,
            log_callback=lambda msg, lvl: log_info(msg, lvl),
            db=db,
        )

        try:
            success, message = manager.run_cleaning(drive, force=force)
        finally:
            drive_reservations.release(drive, owner_id)

        if success:
            log_info(f"Drive {drive} cleaning completed", 'system')
            return jsonify({'success': True, 'message': message})
        else:
            return make_error("cleaning_failed", message, 400)
    except Exception as e:
        current_app.logger.exception("Failed to clean drive")
        return make_error("drive_error", str(e), 500)


@system_bp.route('/api/drive/cleaning-tapes')
@require_role('viewer')
def get_cleaning_tapes():
    """Get list of cleaning tapes and their usage."""
    db = resolve_runtime_dep('db')
    tape_controller = resolve_runtime_dep('tape_controller')
    make_error = resolve_main_attr('_make_error_response')
    try:
        from backend.drive_maintenance import DriveMaintenanceManager
        settings = db.get_settings()
        maintenance_config = settings.get('maintenance', {})

        manager = DriveMaintenanceManager(
            tape_controller,
            config=maintenance_config,
            db=db,
        )

        tapes = manager.get_cleaning_tape_usage()
        return jsonify({'success': True, 'tapes': tapes})
    except Exception as e:
        current_app.logger.exception("Failed to get cleaning tapes")
        return make_error("drive_error", str(e), 500)


@system_bp.route('/api/system/streaming/telemetry', methods=['GET'])
@require_role('viewer')
def get_streaming_telemetry():
    """Return real-time adaptive staging buffer and shoe-shining protection telemetry."""
    pipeline = resolve_runtime_dep('streaming_pipeline')
    db = resolve_runtime_dep('db')
    from backend.streaming_pipeline import get_streaming_config
    cfg = get_streaming_config(db)
    if pipeline and hasattr(pipeline, 'get_stats'):
        stats = pipeline.get_stats()
    else:
        stats = {
            'state': 'idle',
            'buffer_bytes': 0,
            'buffer_fill_pct': 0.0,
            'buffer_health': 0.0,
            'queue_length': 0,
            'high_water_bytes': cfg.resolved_high_water_bytes(),
            'low_water_bytes': cfg.resolved_low_water_bytes(),
            'max_staging_bytes': cfg.resolved_max_bytes(),
            'feeder_rate_bps': 0.0,
            'writer_rate_bps': 0.0,
            'underrun_count': 0.0,
            'reposition_count': 0.0,
        }
    return jsonify({
        'success': True,
        'data': {
            'enabled': cfg.enabled,
            'codec_version': cfg.codec_version,
            **stats,
        },
    })
