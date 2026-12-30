#!/usr/bin/env python3
"""
Tape Duplication Feature for FossilSafe
Implements A/B tape copying for redundancy
"""

import os
import json
import uuid
import logging
import threading
import tempfile
from typing import List, Dict, Optional, Tuple
from datetime import datetime, timezone

from backend.tape.session import TapeSession
from backend.utils.payload_codec import PayloadCodec, sha256_file
from backend.catalog_security import sign_catalog

logger = logging.getLogger(__name__)


class TapeDuplicationEngine:
    """
    Manages tape duplication (A/B copies) for redundancy.
    
    Features:
    - Writes identical backup to two tapes
    - Catalog tracks both copies
    - Restore can use either copy
    - Copy sets are linked by copy_set_id
    """
    
    def __init__(self, db, tape_controller, smb_client, socketio, library_manager=None, drive_allocator=None):
        self.db = db
        self.tape_controller = tape_controller
        self.library_manager = library_manager
        self.drive_allocator = drive_allocator
        self.smb_client = smb_client
        self.socketio = socketio

    def _resolve_dual_drives(self, primary_tape: str, secondary_tape: str, drive: int, duplication_mode: str) -> Optional[Tuple[int, int]]:
        """Return (drive_a, drive_b) when simultaneous dual-drive cloning is possible, else None."""
        mode = (duplication_mode or 'auto').lower()
        if mode == 'sequential':
            return None
        # Check explicit drive list from caller first.
        if self.drive_allocator is not None and hasattr(self.drive_allocator, 'list_compatible_drives'):
            drives = self.drive_allocator.list_compatible_drives([primary_tape, secondary_tape])
            if drives and len(drives) >= 2:
                return int(drives[0]), int(drives[1])
        # Fallback to controller drive inventory count if available.
        ctrl = self.tape_controller
        if ctrl is not None:
            num_drives = getattr(ctrl, 'drive_count', None)
            if num_drives is None and hasattr(ctrl, 'get_drives'):
                try:
                    num_drives = len(ctrl.get_drives() or [])
                except Exception:
                    num_drives = 1
            if num_drives is not None and int(num_drives) >= 2:
                d0 = int(drive) if isinstance(drive, int) else 0
                d1 = 1 if d0 == 0 else 0
                return d0, d1
        return None
    
    def execute_backup_with_duplication(self, job_id: int,
                                       source_path: str,
                                       tapes: List[str],
                                       credential: Optional[Dict] = None,
                                       drive: int = 0,
                                       file_list: Optional[List[Dict]] = None,
                                       compression: str = 'none',
                                       encryption: str = 'none',
                                       encryption_password: Optional[str] = None,
                                       source_type: str = 'smb',
                                       duplication_mode: str = 'auto') -> bool:
        """
        Execute backup with A/B duplication (simultaneous dual-drive when available,
        automatically falling back to sequential two-pass on single-drive appliances).
        """
        if len(tapes) < 2:
            logger.error("Duplication requires at least 2 tapes")
            self.db.update_job_status(
                job_id,
                'failed',
                error='Duplication requires at least 2 tapes'
            )
            return False
        
        primary_tape = tapes[0]
        secondary_tape = tapes[1]
        copy_set_id = str(uuid.uuid4())

        dual_drives = self._resolve_dual_drives(primary_tape, secondary_tape, drive, duplication_mode)
        if dual_drives is not None:
            return self._execute_simultaneous_duplication(
                job_id=job_id,
                source_path=source_path,
                primary_tape=primary_tape,
                secondary_tape=secondary_tape,
                copy_set_id=copy_set_id,
                drive_a=dual_drives[0],
                drive_b=dual_drives[1],
                credential=credential,
                file_list=file_list,
                compression=compression,
                encryption=encryption,
                encryption_password=encryption_password,
                source_type=source_type,
            )
        
        logger.info(
            f"Starting sequential duplicated backup: primary={primary_tape}, "
            f"secondary={secondary_tape}, copy_set={copy_set_id}"
        )
        
        try:
            # Write to primary tape
            self.db.update_job_status(
                job_id,
                'running',
                metadata={
                    'phase': 'primary',
                    'current_tape': primary_tape,
                    'copy_set_id': copy_set_id
                }
            )
            
            self._emit_progress(job_id, 'Writing to primary tape', 0)
            
            primary_files = self._execute_backup_to_tape(
                job_id=job_id,
                tape_barcode=primary_tape,
                source_path=source_path,
                copy_set_id=copy_set_id,
                copy_type='primary',
                credential=credential,
                drive=drive,
                file_list=file_list,
                compression=compression,
                encryption=encryption,
                encryption_password=encryption_password,
                source_type=source_type,
            )
            
            if not primary_files:
                raise Exception("Primary backup failed - no files written")
            
            logger.info(f"Primary backup complete: {len(primary_files)} files")
            
            # Write to secondary tape (duplicate)
            self.db.update_job_status(
                job_id,
                'running',
                metadata={
                    'phase': 'duplicate',
                    'current_tape': secondary_tape,
                    'copy_set_id': copy_set_id
                }
            )
            
            self._emit_progress(job_id, 'Writing to secondary tape (duplicate)', 50)
            
            secondary_files = self._execute_backup_to_tape(
                job_id=job_id,
                tape_barcode=secondary_tape,
                source_path=source_path,
                copy_set_id=copy_set_id,
                copy_type='duplicate',
                credential=credential,
                drive=drive,
                file_list=file_list,
                compression=compression,
                encryption=encryption,
                encryption_password=encryption_password,
                source_type=source_type,
            )
            
            if not secondary_files:
                raise Exception("Secondary backup failed - no files written")
            
            logger.info(f"Secondary backup complete: {len(secondary_files)} files")
            
            # Verify both copies match
            self._emit_progress(job_id, 'Verifying duplication', 90)
            
            if not self._verify_duplication(primary_files, secondary_files):
                raise Exception("Duplication verification failed - mismatch detected")
            
            # Mark complete
            self.db.update_job_status(
                job_id,
                'completed',
                metadata={
                    'duplicated': True,
                    'copy_set_id': copy_set_id,
                    'tapes': [primary_tape, secondary_tape],
                    'files_written': len(primary_files)
                }
            )
            
            self._emit_progress(job_id, 'Duplication complete', 100)
            
            logger.info(
                f"Duplication successful: {len(primary_files)} files on both tapes"
            )
            return True
            
        except Exception as e:
            logger.error(f"Duplication failed: {e}")
            self.db.update_job_status(
                job_id,
                'failed',
                error=f'Duplication error: {str(e)}'
            )
            return False
        finally:
            if hasattr(self.db, 'release_connection'):
                self.db.release_connection()
    
    def _write_signed_catalog(
        self,
        mount_point: str,
        job_id: int,
        tape_barcode: str,
        copy_set_id: str,
        copy_type: str,
        compression: str,
        encryption: str,
        files_written: List[Dict],
    ) -> str:
        """Write a signed per-job v2 catalog into FOSSILSAFE_CATALOGS/ on the tape."""
        from pathlib import Path
        enc_mode = (encryption or 'none').lower()
        if enc_mode == 'software':
            encryption_info = {'enabled': True, 'algorithm': 'aes-256-gcm', 'format': 'fslto02'}
        elif enc_mode == 'hardware':
            encryption_info = {'enabled': True, 'algorithm': 'lto-aes-256', 'format': 'hardware'}
        else:
            encryption_info = {'enabled': False, 'algorithm': 'none', 'format': 'none'}
        sources = sorted({os.path.dirname(f.get('file_path') or '') or '/' for f in files_written if f.get('file_path')})
        catalog_payload = {
            'version': '2.0',
            'catalog_version': 2,
            'job_id': job_id,
            'run_id': f"dup-{job_id}-{copy_set_id[:8]}-{copy_type}",
            'backup_set_id': copy_set_id,
            'tape_barcode': tape_barcode,
            'copy_set_id': copy_set_id,
            'copy_role': copy_type,
            'sources': sources,
            'compression': (compression or 'none').lower(),
            'encryption': encryption_info,
            'checksum_algorithm': 'sha256',
            'tape_sequence': {
                'volume_number': 1,
                'total_volumes': 1,
                'previous_tape': None,
                'next_tape': None,
                'is_final_volume': True,
            },
            'chain_of_trust': {
                'previous_catalog_hash': None,
            },
            'created_at': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
            'files': [
                {
                    'path': f.get('file_path'),
                    'file_path_on_tape': (f.get('file_path_on_tape') or '').lstrip('/'),
                    'size': f.get('file_size', 0),
                    'checksum': f.get('checksum') or '',
                    'stored_sha256': f.get('stored_sha256') or f.get('checksum') or '',
                }
                for f in files_written
            ],
        }
        signed = sign_catalog(catalog_payload)
        cat_dir = Path(mount_point) / 'FOSSILSAFE_CATALOGS'
        cat_dir.mkdir(parents=True, exist_ok=True)
        cat_path = cat_dir / f"job_{job_id}_{copy_type}.json"
        cat_path.write_text(json.dumps(signed, indent=2, sort_keys=True), encoding='utf-8')
        return str(cat_path)

    def _execute_backup_to_tape(self, job_id: int, tape_barcode: str,
                                source_path: str, copy_set_id: str,
                                copy_type: str, credential: Optional[Dict],
                                drive: int = 0,
                                file_list: Optional[List[Dict]] = None,
                                compression: str = 'none',
                                encryption: str = 'none',
                                encryption_password: Optional[str] = None,
                                source_type: str = 'smb') -> List[Dict]:
        """Execute backup to a single tape with codec parity and signed catalog output."""
        files_written = []
        session = TapeSession(
            self.tape_controller,
            tape_barcode,
            "duplication",
            job_id,
            drive=drive,
            library_manager=self.library_manager,
            detail=tape_barcode,
            existing_reservation_owner=job_id,
        )
        try:
            logger.info(f"Loading and mounting tape {tape_barcode}")
            with session:
                mount_point = session.mount_point

                if file_list is not None:
                    source_files = file_list
                elif source_path.startswith('//'):
                    if not credential:
                        raise Exception("SMB credentials required for duplication")
                    source_files = self.smb_client.list_files_recursive(source_path, credential)
                else:
                    source_files = self._enumerate_local_files(source_path)

                for file_info in source_files:
                    copy_meta = self._copy_file_to_tape(
                        file_info, mount_point, source_path, credential,
                        compression=compression,
                        encryption=encryption,
                        encryption_password=encryption_password,
                        source_type=source_type,
                    )

                    if copy_meta:
                        dest_path, stored_sha, plain_sha = copy_meta
                        tape_position = self._get_tape_position(dest_path)

                        file_record = {
                            'job_id': job_id,
                            'tape_barcode': tape_barcode,
                            'file_path': os.path.join(source_path, file_info['path']) if source_path.startswith('//') else file_info['path'],
                            'file_path_on_tape': dest_path.replace(mount_point, ''),
                            'file_size': file_info['size'],
                            'checksum': plain_sha or file_info.get('checksum'),
                            'tape_position': tape_position,
                            'copy_set_id': copy_set_id,
                            'copy_type': copy_type,
                            'archived_at': datetime.now(timezone.utc).isoformat()
                        }

                        self.db.add_archived_file(**file_record)
                        file_record['stored_sha256'] = stored_sha
                        files_written.append(file_record)

                        logger.debug(f"Wrote file: {file_info['path']}")

                if files_written:
                    self._write_signed_catalog(
                        mount_point=mount_point,
                        job_id=job_id,
                        tape_barcode=tape_barcode,
                        copy_set_id=copy_set_id,
                        copy_type=copy_type,
                        compression=compression,
                        encryption=encryption,
                        files_written=files_written,
                    )

            if session.unmount_error is not None:
                raise RuntimeError(
                    f"Failed to unmount {tape_barcode}: {session.unmount_error}"
                ) from session.unmount_error
            if session.unload_error is not None:
                raise RuntimeError(
                    f"Failed to unload {tape_barcode}: {session.unload_error}"
                ) from session.unload_error

            return files_written
        except Exception as e:
            logger.error(f"Failed to backup to {tape_barcode}: {e}")
            raise
        finally:
            if session.unmount_error is not None:
                logger.warning(f"Failed to unmount {tape_barcode}: {session.unmount_error}")
            if session.unload_error is not None:
                logger.warning(f"Failed to unload {tape_barcode}: {session.unload_error}")
    
    def _enumerate_local_files(self, source_path: str) -> List[Dict]:
        """Enumerate files in local directory"""
        import os
        import hashlib
        
        from backend.utils.posix_atomic import QUARANTINE_DIR_NAME

        files = []
        for root, dirs, filenames in os.walk(source_path):
            dirs[:] = [d for d in dirs if d != QUARANTINE_DIR_NAME]
            for filename in filenames:
                filepath = os.path.join(root, filename)
                try:
                    stat = os.stat(filepath)
                    
                    # Calculate checksum
                    checksum = self._calculate_checksum(filepath)
                    
                    files.append({
                        'path': filepath,
                        'relative_path': os.path.relpath(filepath, source_path),
                        'size': stat.st_size,
                        'checksum': checksum
                    })
                except Exception as e:
                    logger.warning(f"Could not process {filepath}: {e}")
        
        return files
    
    def _calculate_checksum(self, filepath: str) -> str:
        """Calculate SHA256 checksum of file"""
        try:
            return sha256_file(filepath, chunk_size=8 * 1024 * 1024)
        except Exception as e:
            logger.warning(f"Checksum failed for {filepath}: {e}")
            return ''
    
    def _copy_file_to_tape(
        self,
        file_info: Dict,
        mount_point: str,
        source_path: str,
        credential: Optional[Dict],
        compression: str = 'none',
        encryption: str = 'none',
        encryption_password: Optional[str] = None,
        source_type: str = 'smb',
    ) -> Optional[Tuple[str, str, str]]:
        """Stage, optionally compress/encrypt via PayloadCodec, and copy file to tape."""
        import shutil

        try:
            relative_path = file_info.get('relative_path', file_info['path'])
            dest_path = os.path.join(mount_point, relative_path.lstrip('/'))
            os.makedirs(os.path.dirname(dest_path), exist_ok=True)

            with tempfile.TemporaryDirectory() as staging_dir:
                staged_file = os.path.join(staging_dir, os.path.basename(relative_path))
                if source_type == 'smb' or source_path.startswith('//'):
                    if not credential:
                        raise Exception("Missing SMB credential")
                    success = self.smb_client.download_file(
                        source_path,
                        credential.get('username', ''),
                        credential.get('password', ''),
                        relative_path,
                        staged_file,
                        credential.get('domain', '')
                    )
                    if not success:
                        raise Exception(f"SMB download failed: {relative_path}")
                elif source_type in ('ssh', 'rsync'):
                    from backend.sources.ssh_source import SSHSource
                    from backend.sources.rsync_source import RsyncSource
                    norm = RsyncSource.normalize_config(credential or {})
                    remote_full = os.path.join(source_path, relative_path)
                    with SSHSource.build_verified_known_hosts_file(self.db, norm['host'], norm['port']) as kh_path:
                        fn = RsyncSource.fetch_file if source_type == 'rsync' else SSHSource.fetch_file
                        if not fn(norm['host'], norm['user'], remote_full, staged_file, norm['port'], known_hosts_path=kh_path):
                            raise Exception(f"{source_type.upper()} download failed: {relative_path}")
                elif source_type in ('s3', 'b2'):
                    from backend.sources.rclone_source import RcloneSource
                    if not RcloneSource.fetch_file_with_config(source_type, credential or {}, relative_path, staged_file):
                        raise Exception(f"Rclone download failed: {relative_path}")
                else:
                    shutil.copy2(file_info['path'], staged_file)

                plain_sha = file_info.get('checksum') or self._calculate_checksum(staged_file)
                encoded_file = PayloadCodec.encode_file(
                    staged_file,
                    staging_dir,
                    compression=compression or 'none',
                    encryption=encryption or 'none',
                    encryption_password=encryption_password,
                )
                stored_sha = plain_sha if encoded_file == staged_file else self._calculate_checksum(encoded_file)
                shutil.copy2(encoded_file, dest_path)

            return dest_path, stored_sha, plain_sha

        except Exception as e:
            logger.error(f"Failed to copy {file_info['path']}: {e}")
            return None
    
    def _get_tape_position(self, file_path: str) -> Optional[int]:
        """
        Get tape position (startblock) from LTFS extended attributes.
        """
        import subprocess
        
        try:
            # Try to get ltfs.startblock xattr
            result = subprocess.run(
                ['getfattr', '-n', 'user.ltfs.startblock', '--only-values', file_path],
                capture_output=True,
                text=True,
                timeout=5
            )
            
            if result.returncode == 0 and result.stdout.strip():
                return int(result.stdout.strip())
        except (Exception, subprocess.SubprocessError):
            pass
        
        return None
    
    def _verify_duplication(self, primary_files: List[Dict], 
                           secondary_files: List[Dict]) -> bool:
        """
        Verify that primary and secondary copies match.
        
        Checks:
        - Same number of files
        - Same file paths
        - Same file sizes
        - Same checksums (if available)
        """
        if len(primary_files) != len(secondary_files):
            logger.error(
                f"File count mismatch: primary={len(primary_files)}, "
                f"secondary={len(secondary_files)}"
            )
            return False
        
        # Sort by file path for comparison
        primary_sorted = sorted(primary_files, key=lambda f: f['file_path'])
        secondary_sorted = sorted(secondary_files, key=lambda f: f['file_path'])
        
        for p, s in zip(primary_sorted, secondary_sorted):
            if p['file_path'] != s['file_path']:
                logger.error(f"Path mismatch: {p['file_path']} vs {s['file_path']}")
                return False
            
            if p['file_size'] != s['file_size']:
                logger.error(
                    f"Size mismatch for {p['file_path']}: "
                    f"{p['file_size']} vs {s['file_size']}"
                )
                return False
            
            if p.get('checksum') and s.get('checksum'):
                if p['checksum'] != s['checksum']:
                    logger.error(
                        f"Checksum mismatch for {p['file_path']}: "
                        f"{p['checksum']} vs {s['checksum']}"
                    )
                    return False
        
        logger.info("Duplication verification passed")
        return True
    
    def _emit_progress(self, job_id: int, message: str, percent: int):
        """Emit progress update via WebSocket"""
        if self.socketio:
            from backend.utils.socketio_auth import emit_authorized_socketio_event
            emit_authorized_socketio_event(self.socketio, 'job_progress', {
                'job_id': job_id,
                'message': message,
                'percent': percent
            })
    
    def get_duplicate_copy(self, copy_set_id: str) -> List[Dict]:
        """
        Get all files in a duplicate copy set.
        
        Returns:
            List of file records from both tapes
        """
        files = self.db.search_archived_files_by_copy_set(copy_set_id)
        return files
    
    def restore_from_any_copy(self, file_id: int) -> Optional[Dict]:
        """
        Find any available copy of a file (primary or duplicate).
        Prefers primary, falls back to duplicate if primary tape unavailable.
        
        Returns:
            File record to use for restore, or None if no copy available
        """
        # Get file record
        file_record = self.db.get_archived_file_by_id(file_id)
        if not file_record:
            return None
        
        copy_set_id = file_record.get('copy_set_id')
        if not copy_set_id:
            # No duplication, return as-is
            return file_record
        
        # Get all copies in this set
        all_copies = self.get_duplicate_copy(copy_set_id)
        
        # Filter to this specific file
        file_path = file_record['file_path']
        copies = [c for c in all_copies if c['file_path'] == file_path]
        
        if not copies:
            return file_record
        
        # Prefer primary copy
        primary = next((c for c in copies if c.get('copy_type') == 'primary'), None)
        if primary:
            return primary
        
        # Fall back to any available copy
        return copies[0]

    def _execute_simultaneous_duplication(
        self,
        *,
        job_id: int,
        source_path: str,
        primary_tape: str,
        secondary_tape: str,
        copy_set_id: str,
        drive_a: int,
        drive_b: int,
        credential: Optional[Dict] = None,
        file_list: Optional[List[Dict]] = None,
        compression: str = 'none',
        encryption: str = 'none',
        encryption_password: Optional[str] = None,
        source_type: str = 'smb',
    ) -> bool:
        """Read each source file once and fan out concurrently to Drive A and Drive B."""
        import shutil
        from pathlib import Path
        from concurrent.futures import ThreadPoolExecutor

        logger.info(
            f"Starting simultaneous dual-drive cloning: primary={primary_tape} (drive {drive_a}), "
            f"secondary={secondary_tape} (drive {drive_b}), copy_set={copy_set_id}"
        )

        self.db.update_job_status(
            job_id,
            'running',
            metadata={
                'phase': 'simultaneous_duplication',
                'primary_tape': primary_tape,
                'secondary_tape': secondary_tape,
                'drive_a': drive_a,
                'drive_b': drive_b,
                'copy_set_id': copy_set_id,
                'duplication_mode': 'simultaneous',
            },
        )

        # Acquire both drive reservations cleanly (fallback to sequential if unavailable).
        acquired = []
        if self.drive_allocator is not None and hasattr(self.drive_allocator, 'acquire_pair'):
            pair = self.drive_allocator.acquire_pair(job_id, [drive_a, drive_b])
            if not pair:
                logger.warning("Dual drives unavailable; falling back to sequential two-pass duplication")
                return self.execute_backup_with_duplication(
                    job_id=job_id,
                    source_path=source_path,
                    tapes=[primary_tape, secondary_tape],
                    credential=credential,
                    drive=drive_a,
                    file_list=file_list,
                    compression=compression,
                    encryption=encryption,
                    encryption_password=encryption_password,
                    source_type=source_type,
                    duplication_mode='sequential',
                )
            acquired = list(pair)

        session_a = TapeSession(
            self.tape_controller, primary_tape, "duplication_a", job_id,
            drive=drive_a, library_manager=self.library_manager,
            detail=primary_tape, existing_reservation_owner=job_id,
        )
        session_b = TapeSession(
            self.tape_controller, secondary_tape, "duplication_b", job_id,
            drive=drive_b, library_manager=self.library_manager,
            detail=secondary_tape, existing_reservation_owner=job_id,
        )
        files_a: List[Dict] = []
        files_b: List[Dict] = []
        err_a: Optional[Exception] = None
        err_b: Optional[Exception] = None

        try:
            # Resolve source file list once.
            if file_list is not None:
                source_files = list(file_list)
            elif source_path.startswith('//'):
                if not credential:
                    raise RuntimeError("SMB credentials required for duplication")
                source_files = list(self.smb_client.list_files_recursive(source_path, credential))
            else:
                source_files = []
                for root, _, names in os.walk(source_path):
                    for nm in sorted(names):
                        full = os.path.join(root, nm)
                        rel = os.path.relpath(full, source_path)
                        source_files.append({'path': full, 'relative_path': rel, 'size': os.path.getsize(full)})

            with session_a, session_b, tempfile.TemporaryDirectory(prefix='fs_dualdup_') as stage_dir:
                mount_a = session_a.mount_point
                mount_b = session_b.mount_point

                def _copy_to_mount(staged_src: str, dest_root: str, rel: str, barcode: str, copy_type: str, info: Dict, digest: str, stored_digest: str):
                    norm_rel = os.path.normpath(rel.lstrip('/'))
                    if norm_rel.split('/')[0] in ('..', '.') or norm_rel.upper().startswith('FOSSILSAFE_'):
                        raise ValueError(f"Unsafe or reserved path: {rel}")
                    dest_path = os.path.join(dest_root, norm_rel)
                    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
                    shutil.copyfile(staged_src, dest_path)
                    rec = {
                        'job_id': job_id,
                        'tape_barcode': barcode,
                        'file_path': info.get('relative_path') or info.get('path'),
                        'file_name': os.path.basename(norm_rel),
                        'file_size': info.get('size', os.path.getsize(staged_src)),
                        'checksum': digest,
                        'stored_sha256': stored_digest,
                        'file_path_on_tape': norm_rel,
                        'copy_set_id': copy_set_id,
                        'copy_type': copy_type,
                        'compression': (compression or 'none').lower(),
                        'encryption_algorithm': 'aes-256-gcm' if encryption == 'software' else 'none',
                        'is_encrypted': encryption == 'software',
                    }
                    return rec

                with ThreadPoolExecutor(max_workers=2) as pool:
                    for idx, finfo in enumerate(source_files, start=1):
                        rel = finfo.get('relative_path') or finfo.get('path')
                        src_file = finfo['path']
                        if not os.path.isabs(src_file) and source_path and not source_path.startswith('//'):
                            src_file = os.path.join(source_path, rel)
                        raw_stage = os.path.join(stage_dir, f"src_{idx}")
                        if source_path.startswith('//') and self.smb_client:
                            ok_dl = self.smb_client.download_file(
                                source_path, credential.get('username', ''), credential.get('password', ''),
                                rel, raw_stage, credential.get('domain', ''),
                            )
                            if not ok_dl:
                                raise RuntimeError(f"SMB download failed: {rel}")
                        else:
                            shutil.copyfile(src_file, raw_stage)

                        plain_sha = sha256_file(raw_stage)
                        send_path = raw_stage
                        if (compression and compression != 'none') or encryption == 'software':
                            send_path = PayloadCodec.encode_file(
                                raw_stage,
                                stage_dir,
                                compression=compression or 'none',
                                encryption=encryption or 'none',
                                encryption_password=encryption_password,
                            )
                        stored_sha = sha256_file(send_path)

                        fut_a = None if err_a else pool.submit(_copy_to_mount, send_path, mount_a, rel, primary_tape, 'primary', finfo, plain_sha, stored_sha)
                        fut_b = None if err_b else pool.submit(_copy_to_mount, send_path, mount_b, rel, secondary_tape, 'duplicate', finfo, plain_sha, stored_sha)

                        if fut_a is not None:
                            try:
                                files_a.append(fut_a.result())
                            except Exception as exc:
                                err_a = exc
                                logger.error(f"Dual-drive Copy A ({primary_tape}) failed on {rel}: {exc}")
                        if fut_b is not None:
                            try:
                                files_b.append(fut_b.result())
                            except Exception as exc:
                                err_b = exc
                                logger.error(f"Dual-drive Copy B ({secondary_tape}) failed on {rel}: {exc}")

                        # Clean temp staged files promptly (bounded disk footprint).
                        cleanup_paths = {raw_stage}
                        if send_path and send_path != raw_stage:
                            cleanup_paths.add(send_path)
                        for p in cleanup_paths:
                            if os.path.exists(p):
                                try:
                                    os.unlink(p)
                                except OSError:
                                    pass

                        if err_a and err_b:
                            break

                # Write independent signed v2 catalogs for healthy copy/copies.
                if files_a and err_a is None:
                    self._write_signed_catalog(mount_a, job_id, primary_tape, copy_set_id, 'primary', compression, encryption, files_a)
                    if hasattr(self.db, 'batch_insert_archived_files'):
                        self.db.batch_insert_archived_files(files_a)
                if files_b and err_b is None:
                    self._write_signed_catalog(mount_b, job_id, secondary_tape, copy_set_id, 'duplicate', compression, encryption, files_b)
                    if hasattr(self.db, 'batch_insert_archived_files'):
                        self.db.batch_insert_archived_files(files_b)

            if err_a is None and err_b is None and self._verify_duplication(files_a, files_b):
                self.db.update_job_status(
                    job_id,
                    'completed',
                    metadata={
                        'duplicated': True,
                        'duplication_mode': 'simultaneous',
                        'copy_set_id': copy_set_id,
                        'tapes': [primary_tape, secondary_tape],
                        'files_written': len(files_a),
                    },
                )
                return True

            if err_a is None and err_b is not None:
                self.db.update_job_status(
                    job_id,
                    'warning',
                    error=f"Partial duplication: Copy A ({primary_tape}) succeeded, Copy B ({secondary_tape}) failed: {err_b}",
                    metadata={
                        'duplicated': False,
                        'partial_duplication': True,
                        'duplication_mode': 'simultaneous',
                        'copy_set_id': copy_set_id,
                        'healthy_copy_tape': primary_tape,
                        'failed_copy_tape': secondary_tape,
                        'files_written': len(files_a),
                    },
                )
                return True

            if err_b is None and err_a is not None:
                self.db.update_job_status(
                    job_id,
                    'warning',
                    error=f"Partial duplication: Copy B ({secondary_tape}) succeeded, Copy A ({primary_tape}) failed: {err_a}",
                    metadata={
                        'duplicated': False,
                        'partial_duplication': True,
                        'duplication_mode': 'simultaneous',
                        'copy_set_id': copy_set_id,
                        'healthy_copy_tape': secondary_tape,
                        'failed_copy_tape': primary_tape,
                        'files_written': len(files_b),
                    },
                )
                return True

            raise RuntimeError(f"Both copies failed: A={err_a}, B={err_b}")
        except Exception as exc:
            logger.error(f"Simultaneous duplication failed: {exc}")
            self.db.update_job_status(job_id, 'failed', error=f"Duplication error: {exc}")
            return False
        finally:
            if acquired and self.drive_allocator is not None and hasattr(self.drive_allocator, 'release_pair'):
                try:
                    self.drive_allocator.release_pair(job_id, acquired)
                except Exception:
                    pass
            if hasattr(self.db, 'release_connection'):
                self.db.release_connection()
