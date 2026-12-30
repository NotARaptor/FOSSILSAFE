import re
import os
from collections.abc import Mapping
from typing import Tuple, Optional

def validate_job_name(name: str) -> Tuple[bool, Optional[str]]:
    """Validate job name"""
    if not name:
        return False, "Job name is required"
    if not isinstance(name, str):
        return False, "Job name must be a string"
    if len(name) > 255:
        return False, "Job name is too long (max 255 characters)"
    if len(name) < 2:
        return False, "Job name is too short (min 2 characters)"
    return True, None

def validate_barcode(barcode: str) -> Tuple[bool, Optional[str]]:
    """Validate tape barcode"""
    if not barcode:
        return False, "Barcode is required"
    # Relaxed validation for manual naming (appliance usage)
    if not re.match(r'^[A-Z0-9_-]{1,32}$', barcode):
        return False, "Invalid barcode (must be 1-32 chars, A-Z, 0-9, -, _)"
    return True, None

def validate_smb_path(path: str) -> Tuple[bool, Optional[str]]:
    """Validate SMB path format"""
    if not path:
        return False, "SMB path is required"
    if not path.startswith('smb://'):
        return False, "SMB path must start with smb://"
    
    # Check for command injection characters
    if re.search(r'[;&|`$<>(){}\[\]\\]', path):
        return False, "SMB path contains invalid characters"
        
    parts = path.replace('smb://', '').split('/')
    if len(parts) < 2 or not parts[0]:
        return False, "SMB path must include host and share (e.g. smb://host/share)"
        
    return True, None

def validate_tape_identifier(barcode: str, tape_controller=None, db=None) -> Tuple[bool, Optional[str]]:
    """Validate a tape identifier (barcode or manual name)."""
    if not barcode:
        return False, "Barcode or tape name is required"
    
    # Allow any non-empty identifier in drive-only mode
    if tape_controller and tape_controller.is_drive_only():
        return True, None
        
    # Allow identifiers already registered in the database
    if db:
        try:
            if db.get_tape(barcode):
                return True, None
        except Exception:
            pass
            
    return validate_barcode(barcode)

def validate_local_path(path_str: str) -> Tuple[bool, Optional[str]]:
    """
    Validate a local filesystem path for safety.
    Prevents access to sensitive system directories.
    """
    if not path_str:
        return False, "Path is required"
    
    try:
        path = os.path.realpath(path_str)

        # Deny root
        if path == '/':
            return False, "Root directory backup is not allowed"

        from backend import config_store
        data_dir = os.path.realpath(config_store.get_data_dir())
        install_dir = os.path.realpath('/opt/fossilsafe')
        browser_ready_dir = os.path.realpath(os.path.join(data_dir, 'staging', 'ready'))

        # Permit browser-staged uploads inside staging/ready while blocking the rest of data_dir.
        if path == browser_ready_dir or path.startswith(browser_ready_dir + os.sep):
            return True, None

        restricted_prefixes = [
            '/proc', '/sys', '/dev', '/run', '/var/run', '/boot', '/etc', '/bin', '/sbin', '/usr/bin', '/usr/sbin',
            '/private/etc', '/private/var/db', data_dir, install_dir,
        ]

        for prefix in restricted_prefixes:
            if path == prefix or path.startswith(prefix + os.sep):
                return False, f"Access to restricted system path '{prefix}' is not allowed"

        return True, None
        
    except Exception as e:
        return False, f"Invalid path format: {e}"

def validate_nfs_server(server: str) -> Tuple[bool, Optional[str]]:
    """Validate NFS server hostname or IP."""
    from backend.sources.nfs_source import validate_nfs_server as _validate_nfs_server
    return _validate_nfs_server(server)

def validate_nfs_export(export_path: str) -> Tuple[bool, Optional[str]]:
    """Validate NFS export path."""
    from backend.sources.nfs_source import validate_nfs_export as _validate_nfs_export
    return _validate_nfs_export(export_path)

def validate_key_format(key: str) -> Tuple[bool, Optional[str]]:
    """Validate format of a key (e.g. API key)"""
    if not key:
        return False, "Key is required"
    if not re.match(r'^[A-Za-z0-9_-]{16,128}$', key):
        return False, "Invalid key format"
    return True, None

def validate_slot(slot: object) -> Tuple[bool, Optional[str]]:
    """Validate tape library slot number"""
    try:
        s = int(str(slot))
        if s < 0 or s > 10000:
            return False, f"Invalid slot number: {s}"
        return True, None
    except (TypeError, ValueError):
        return False, f"Invalid slot: {slot}"


def validate_webhook_url(url: str) -> Tuple[bool, Optional[str]]:
    """Validate an outbound webhook URL and guard against SSRF."""
    import ipaddress
    import socket
    from urllib.parse import urlparse

    if not isinstance(url, str) or not url.strip():
        return False, "Webhook URL is required"
    cleaned = url.strip()
    if len(cleaned) > 2048:
        return False, "Webhook URL is too long"

    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        return False, "Webhook URL must use http or https"
    hostname = parsed.hostname
    if not hostname:
        return False, "Webhook URL must include a hostname"
    if parsed.username or parsed.password:
        return False, "Embedded credentials in webhook URL are not allowed"

    if os.environ.get("FOSSILSAFE_ALLOW_INTERNAL_WEBHOOKS", "").lower() in ("1", "true", "yes"):
        return True, None

    if hostname.lower() in ("localhost", "localhost.localdomain") or hostname.lower().endswith(".localhost"):
        return False, "Webhook host is restricted (localhost)"

    def _is_disallowed_ip(ip_obj) -> bool:
        return (
            ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_unspecified
            or getattr(ip_obj, "is_reserved", False)
        )

    try:
        ip_obj = ipaddress.ip_address(hostname)
        if _is_disallowed_ip(ip_obj):
            return False, f"Webhook IP {hostname} is restricted"
        return True, None
    except ValueError:
        pass

    try:
        addrinfo = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        for family, _, _, _, sockaddr in addrinfo:
            ip_str = sockaddr[0].split("%")[0]
            ip_obj = ipaddress.ip_address(ip_str)
            if _is_disallowed_ip(ip_obj):
                return False, f"Webhook host resolves to restricted IP ({ip_str})"
    except socket.gaierror:
        # Unresolvable hostnames fail later on delivery; syntax/scheme checks still hold.
        pass

    return True, None

def validate_drive(drive: object) -> Tuple[bool, Optional[str]]:
    """Validate tape drive number"""
    try:
        d = int(str(drive))
        if d < 0 or d > 32:
            return False, f"Invalid drive number: {d}"
        return True, None
    except (TypeError, ValueError):
        return False, f"Invalid drive: {drive}"


def is_cleaning_barcode(barcode: str) -> bool:
    """Return True when a barcode identifies a universal/LTO cleaning cartridge."""
    cleaned = str(barcode or "").strip().upper()
    if not cleaned:
        return False
    return cleaned.startswith("CLN") or cleaned.endswith(("CU", "CLN", "CLEAN"))


def is_cleaning_media(tape, barcode=None):
    """Treat any positive label or inventory signal as maintenance-only."""
    if is_cleaning_barcode(barcode):
        return True
    if not isinstance(tape, Mapping):
        return False
    return (is_cleaning_barcode(tape.get("barcode"))
            or any(tape.get(k) in (True, 1, "1", "true", "True")
                   for k in ("is_cleaning_tape", "is_cleaning", "is_cleaning_media"))
            or any(str(tape.get(k, "")).strip().lower() in ("cleaning", "cleaning tape", "cleaning cartridge", "cleaner")
                   for k in ("type", "media_type", "status")))


def cleaning_cartridge(barcode, db=None):
    if is_cleaning_barcode(barcode):
        return True
    if db is None or not barcode:
        return False
    code = str(barcode).strip()
    if is_cleaning_media(db.get_tape(code)):
        return True
    return code != code.upper() and is_cleaning_media(db.get_tape(code.upper()))


def validate_data_tape_eligibility(
    barcodes: list,
    db=None,
    operation: str = "data",
) -> Tuple[bool, Optional[str]]:
    """Ensure every tape barcode in a data/read operation is a non-cleaning, non-placeholder cartridge."""
    if not isinstance(barcodes, list):
        return False, "tapes must be a list of barcodes"

    for raw in barcodes:
        barcode = str(raw or "").strip()
        if not barcode:
            return False, "Empty tape barcode or drive placeholder is not eligible"
        if not isinstance(raw, str):
            return False, "Tape barcodes must be strings"
        if is_cleaning_barcode(barcode):
            return False, f"Cleaning cartridge {barcode} is not eligible for {operation} operations"
        if db is not None:
            try:
                tape = db.get_tape(barcode)
                if barcode != barcode.upper() and is_cleaning_media(db.get_tape(barcode.upper())):
                    return False, f"Cleaning cartridge {barcode} is not eligible for {operation} operations"
            except Exception:
                return False, "Unable to verify tape eligibility"
            if isinstance(tape, Mapping):
                if is_cleaning_media(tape):
                    return False, f"Cleaning cartridge {barcode} is not eligible for {operation} operations"
                if tape.get("is_placeholder") or tape.get("status") in ("empty", "error", "offline"):
                    return False, f"Tape {barcode} is in ineligible status '{tape.get('status')}'"
                if operation in ("backup", "archive"):
                    if tape.get("status") == "reserved" and tape.get("reserved_by_job") is not None:
                        return False, f"Tape {barcode} is currently reserved by job {tape.get('reserved_by_job')}"
                    if tape.get("status") == "full":
                        return False, f"Tape {barcode} is marked full and cannot accept new {operation} writes"

    return True, None


LTO_GENERATION_SPECS = {
    'L5': ('LTO-5', 1500000000000),
    'L6': ('LTO-6', 2500000000000),
    'L7': ('LTO-7', 6000000000000),
    'M8': ('LTO-8', 12000000000000),
    'L8': ('LTO-8', 12000000000000),
    'L9': ('LTO-9', 18000000000000),
    'LA': ('LTO-10', 36000000000000),
}


def infer_lto_generation(barcode: Optional[str]) -> Tuple[str, int]:
    """Infer LTO generation label and native capacity bytes from a barcode suffix."""
    if barcode and len(barcode) >= 2:
        suffix = barcode.strip()[-2:].upper()
        if suffix in LTO_GENERATION_SPECS:
            return LTO_GENERATION_SPECS[suffix]
    return 'Unknown', 2500000000000
