from flask import Blueprint, jsonify
from backend.auth import require_role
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
    from flask import current_app
    avail = getattr(current_app, 'hardware_availability', {}) or {}
    return jsonify({
        'version': appliance_version(),
        'hostname': os.uname().nodename,
        'uptime': _get_uptime(),
        'load_avg': os.getloadavg(),
        'hardware_available': bool(avail.get('hardware_available', bool(getattr(current_app, 'tape_controller', None)))),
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
    from flask import current_app
    library_manager = getattr(current_app, 'library_manager', None)
    
    if not library_manager:
        # Fallback for single library mode
        tape_controller = getattr(current_app, 'tape_controller', None)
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
    from flask import current_app
    db = getattr(current_app, 'db', None)
    tape_controller = getattr(current_app, 'tape_controller', None)
    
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
                
                # Check for active hardware-locking jobs (wipe/format)
                active_jobs = db.get_active_jobs()
                hardware_locked = any(j.get('job_type') in ('tape_wipe', 'tape_format', 'tape_move', 'tape_import', 'tape_export') for j in active_jobs)
            
            # Get Library Info for precise slot count and drive-only flag
            if hasattr(tape_controller, 'get_library_info'):
                if db and hardware_locked:
                    current_app.log_info("Skipping get_library_info - bus is locked by active erase/format operation", "system")
                    lib_info = getattr(tape_controller, '_library_info_cache', None)
                else:
                    lib_info = tape_controller.get_library_info()
                if isinstance(lib_info, dict):
                    total_slots = lib_info.get('slots', total_slots)
                    mailslot_enabled = lib_info.get('mailslot_enabled', False)
                    mailslot_count = lib_info.get('mailslot_count', 0)
                
        except Exception as e:
            current_app.log_error(f"Error getting tape stats: {e}", "system")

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
    
    data = request.get_json()
    if not data:
        return jsonify({'success': False, 'error': 'No data provided'}), 400
        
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
    from flask import current_app, Response
    
    # Check if metrics service is available
    metrics_service = getattr(current_app, 'metrics_service', None)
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
        current_app.log_error(f"Error generating metrics: {e}", "system")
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
    from flask import current_app
    from backend.streaming_pipeline import get_streaming_config
    
    config = get_streaming_config(current_app.db)
    return jsonify({'success': True, 'data': config.__dict__})

@system_bp.route('/api/system/streaming', methods=['POST'])
@require_role('admin')
def update_streaming_config():
    """Update streaming pipeline configuration."""
    from flask import request, current_app
    
    data = request.get_json(silent=True) or {}
    db = current_app.db
    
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
    from flask import current_app
    health_service = getattr(current_app, 'health_service', None)
    tape_controller = getattr(current_app, 'tape_controller', None)
    db = getattr(current_app, 'db', None)
    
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
