"""
Catalog rebuild engine.
Scans tapes and reconstructs the database from embedded catalogs.
"""
import hashlib
import json
import logging
import os
import secrets
from typing import Dict, List, Optional, Tuple
from pathlib import Path
from backend.catalog_security import verify_catalog, get_trust_level, compute_catalog_hash

logger = logging.getLogger(__name__)


class CatalogRebuildEngine:
    """Rebuilds database catalog from tape metadata."""

    def __init__(self, db, tape_controller, trusted_public_keys: Optional[List[str]] = None):
        self.db = db
        self.tape_controller = tape_controller
        self.trusted_public_keys = list(trusted_public_keys or [])
        self.discovered_catalogs = []
        self.trust_results = {}
        self.discovery_token: Optional[str] = None
        self.last_import_stats: Dict[str, int] = {
            'created': 0,
            'matched': 0,
            'rejected': 0,
            'incomplete': 0,
        }

    def _refresh_discovery_token(self) -> str:
        nonce = secrets.token_hex(16)
        payload = json.dumps(self.discovered_catalogs, sort_keys=True, default=str)
        self.discovery_token = hashlib.sha256(f"{nonce}:{payload}".encode('utf-8')).hexdigest()
        return self.discovery_token

    @staticmethod
    def _derive_signer_id(catalog: Dict) -> str:
        security = catalog.get('security') or {}
        if security.get('signing_key_id'):
            return str(security['signing_key_id'])
        pub = (security.get('public_key') or '').strip()
        if pub:
            return f"appliance_key_{hashlib.sha256(pub.encode('utf-8')).hexdigest()[:12]}"
        return 'unsigned'

    @staticmethod
    def _derive_run_identity(catalog: Dict) -> Tuple[str, str, str, bool]:
        signer_id = CatalogRebuildEngine._derive_signer_id(catalog)
        set_id = str(catalog.get('backup_set_id') or '')
        if catalog.get('version') == '2.0':
            return signer_id, set_id, str(catalog.get('run_id') or ''), False
        cat_hash = ((catalog.get('security') or {}).get('catalog_hash') or compute_catalog_hash(catalog))
        legacy_run = f"legacy:{cat_hash}:{catalog.get('tape_barcode') or ''}:{catalog.get('job_id') or 0}"
        return signer_id, set_id, legacy_run, True

    @staticmethod
    def _group_fingerprint(group: List[Dict]) -> str:
        canonical = []
        for cat in sorted(
            group,
            key=lambda c: (
                int((c.get('tape_sequence') or {}).get('volume_number', 1) or 1),
                str(c.get('tape_barcode') or ''),
            ),
        ):
            cat_hash = ((cat.get('security') or {}).get('catalog_hash') or compute_catalog_hash(cat))
            files_digest = sorted(
                (
                    str(it.get('file_path') or it.get('path') or ''),
                    str(it.get('file_path_on_tape') or ''),
                    str(it.get('checksum') or ''),
                    int(it.get('file_size', it.get('size', 0)) or 0),
                )
                for it in (cat.get('files') or [])
            )
            canonical.append({
                'tape_barcode': cat.get('tape_barcode'),
                'volume_number': (cat.get('tape_sequence') or {}).get('volume_number', 1),
                'catalog_hash': cat_hash,
                'files': files_digest,
            })
        encoded = json.dumps(canonical, sort_keys=True, separators=(',', ':'))
        return hashlib.sha256(encoded.encode('utf-8')).hexdigest()

    @staticmethod
    def _combine_trust_levels(levels: List[str]) -> str:
        """Return worst trust level across multiple catalogs on a tape."""
        if not levels:
            return 'partial'
        if any(level not in ('trusted', 'partial') for level in levels):
            return 'untrusted'
        if 'partial' in levels:
            return 'partial'
        return 'trusted'

    def scan_tape_for_catalogs(self, tape_barcode: str) -> List[Dict]:
        """
        Load tape, discover all per-job catalogs in FOSSILSAFE_CATALOGS/ (plus
        legacy root FOSSILSAFE_CATALOG.json), and verify each signature.
        """
        from backend.drive_reservations import drive_reservations
        from backend.tape.drive_allocator import DriveAllocator
        mounted = False
        loaded_only = False
        lib_id = getattr(self.tape_controller, 'library_id', None) or 'default'
        owner_id = f"catalog_scan:{tape_barcode}"
        allocator = DriveAllocator(self.tape_controller, drive_reservations)
        existing_res = drive_reservations.get_reservation(0, library_id=lib_id)
        acquired_here = False
        selected_drive = 0
        if not (existing_res and existing_res.get('owner_type') in ('recovery_rebuild', 'recovery_scan')):
            allocated = allocator.allocate_drive("catalog_scan", owner_id, library_id=lib_id)
            if allocated is None:
                logger.warning(f"Skipping catalog scan for {tape_barcode}: no available drive")
                return []
            selected_drive = allocated
            acquired_here = True

        try:
            logger.info(f"Scanning tape {tape_barcode} for catalogs")
            
            success, mount_point = self.tape_controller.load_and_mount_tape(tape_barcode)
            if not success:
                logger.error(f"Failed to mount tape {tape_barcode}: {mount_point}")
                loaded_only = True
                return []
            mounted = True

            mount_root = Path(mount_point)
            catalog_paths: List[Path] = []
            catalogs_dir = mount_root / "FOSSILSAFE_CATALOGS"
            if catalogs_dir.is_dir() and not catalogs_dir.is_symlink():
                catalog_paths.extend(sorted(catalogs_dir.glob("*.json")))

            legacy_path = mount_root / "FOSSILSAFE_CATALOG.json"

            catalogs: List[Dict] = []
            seen_job_ids = set()
            trust_levels: List[str] = []
            per_catalog_trust: List[Dict] = []

            def _read_and_verify(path: Path) -> Optional[Dict]:
                if path.is_symlink():
                    logger.warning(f"Skipping symlinked catalog on tape {tape_barcode}: {path}")
                    return None
                with open(path, 'r') as f:
                    data = json.load(f)
                is_valid, message = verify_catalog(data, trusted_public_keys=self.trusted_public_keys)
                if data.get('tape_barcode') != tape_barcode:
                    raise ValueError("Catalog barcode does not match loaded cartridge")
                trust_level = get_trust_level(data, trusted_public_keys=self.trusted_public_keys)
                data['_trust_level'] = trust_level
                data['_verification_message'] = message
                data['_catalog_file'] = path.name
                trust_levels.append(trust_level)
                per_catalog_trust.append({
                    'file': path.name,
                    'job_id': data.get('job_id'),
                    'valid': is_valid,
                    'message': message,
                    'trust_level': trust_level,
                })
                return data

            for cat_path in catalog_paths:
                try:
                    data = _read_and_verify(cat_path)
                    if data is not None:
                        catalogs.append(data)
                        if data.get('job_id') is not None:
                            seen_job_ids.add(data.get('job_id'))
                except Exception as e:
                    logger.warning(f"Failed to read catalog {cat_path}: {e}")
                    trust_levels.append('untrusted')

            # Include legacy root catalog if no per-job catalogs exist or if it holds an unindexed job
            if legacy_path.exists() and not legacy_path.is_symlink():
                try:
                    with open(legacy_path, 'r') as f:
                        legacy_preview = json.load(f)
                    if not catalogs or legacy_preview.get('job_id') not in seen_job_ids:
                        data = _read_and_verify(legacy_path)
                        if data is not None:
                            catalogs.append(data)
                except Exception as e:
                    logger.warning(f"Failed to read legacy catalog {legacy_path}: {e}")
                    trust_levels.append('untrusted')

            if not catalogs:
                logger.warning(f"No catalog found on tape {tape_barcode} (legacy tape)")
                return []

            # A damaged guide must not silently count as a trusted volume.
            # Individual signed jobs remain independently recoverable.
            from backend.portable_recovery import validate_existing
            try:
                validate_existing(mount_root, tape_barcode, self.trusted_public_keys)
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                logger.warning("Recovery metadata on %s failed validation: %s", tape_barcode, exc)
                trust_levels.append("untrusted")
                per_catalog_trust.append(dict(file="FOSSILSAFE_CATALOG_INDEX.json",
                    valid=False, trust_level="untrusted", message=str(exc)))
            overall_trust = self._combine_trust_levels(trust_levels)
            try:
                self.db.update_tape_trust_status(tape_barcode, overall_trust)
            except Exception as e:
                logger.warning(f"Failed to update trust status for {tape_barcode}: {e}")

            self.trust_results[tape_barcode] = {
                'valid': overall_trust == 'trusted',
                'message': f"Verified {len(catalogs)} catalog(s)",
                'trust_level': overall_trust,
                'catalogs': per_catalog_trust,
            }
            logger.info(f"Tape {tape_barcode}: discovered {len(catalogs)} catalog(s) (trust: {overall_trust})")
            return catalogs

        except Exception as e:
            logger.exception(f"Error scanning tape {tape_barcode}")
            return []
        finally:
            if mounted:
                try:
                    if self.tape_controller.unmount_tape(tape_barcode) is False:
                        raise RuntimeError("Cartridge cleanup failed")
                except Exception as unmount_err:
                    if acquired_here:
                        allocator.release_drive(selected_drive, owner_id, library_id=lib_id)
                    raise RuntimeError(f"Failed to unmount tape {tape_barcode}") from unmount_err
            elif loaded_only and hasattr(self.tape_controller, 'unload_tape'):
                try:
                    self.tape_controller.unload_tape(drive=selected_drive)
                except Exception as unload_err:
                    logger.warning(f"Failed to unload tape {tape_barcode} after mount failure: {unload_err}")
            if acquired_here:
                allocator.release_drive(selected_drive, owner_id, library_id=lib_id)
    
    def scan_tape_for_catalog(self, tape_barcode: str) -> Optional[Dict]:
        """
        Load tape, read latest catalog, verify signature.
        
        Returns:
            Latest catalog dict if found, None otherwise
        """
        catalogs = self.scan_tape_for_catalogs(tape_barcode)
        return catalogs[-1] if catalogs else None
    
    def rebuild_from_tapes(self, tape_barcodes: List[str]) -> Dict:
        """
        Scan multiple tapes and rebuild catalog.
        
        Returns:
            Summary dict with statistics
        """
        logger.info(f"Starting catalog rebuild from {len(tape_barcodes)} tapes")
        
        self.discovered_catalogs = []
        self.trust_results = {}
        
        # Scan all tapes and collect ALL per-job catalogs on each tape
        for barcode in tape_barcodes:
            catalogs = self.scan_tape_for_catalogs(barcode)
            if catalogs:
                self.discovered_catalogs.extend(catalogs)
            elif barcode not in self.trust_results:
                self.trust_results[barcode] = dict(valid=False, trust_level='untrusted', message='No readable catalog')
        
        # Group by backup sets
        backup_sets = {}
        for catalog in self.discovered_catalogs:
            backup_set_id = catalog.get('backup_set_id')
            if backup_set_id not in backup_sets:
                backup_sets[backup_set_id] = []
            backup_sets[backup_set_id].append(catalog)
        
        accepted, rejected = self._validated_runs()
        rejected.update(tag for tag, outcome in self.trust_results.items() if not outcome['valid'])
        for barcode in rejected:
            self.trust_results.setdefault(barcode, {}).update(
                valid=False, trust_level='untrusted', message='Invalid or incomplete catalog set')
            self.db.update_tape_trust_status(barcode, 'untrusted')

        # Compute binding discovery token covering exact scanned catalog snapshots
        self._refresh_discovery_token()

        # Calculate statistics
        total_files = sum(cat.get('total_files', 0) for cat in self.discovered_catalogs)
        total_bytes = sum(cat.get('total_bytes', 0) for cat in self.discovered_catalogs)
        
        trusted_count = sum(1 for r in self.trust_results.values() if r['trust_level'] == 'trusted')
        partial_count = sum(1 for r in self.trust_results.values() if r['trust_level'] == 'partial')
        untrusted_count = sum(1 for r in self.trust_results.values() if r['trust_level'] == 'untrusted')
        
        summary = {
            'tapes_scanned': len(tape_barcodes),
            'catalogs_found': len(self.discovered_catalogs),
            'incomplete_or_invalid': sorted(rejected),
            'verified_runs': len(accepted),
            'missing_dependencies': self.missing_dependencies(accepted, db=self.db),
            'legacy_sequence_unknown': any(c.get('version') != '2.0' for c in self.discovered_catalogs),
            'backup_sets': len(backup_sets),
            'total_files': total_files,
            'total_bytes': total_bytes,
            'discovery_token': self.discovery_token,
            'trust_summary': {
                'trusted': trusted_count,
                'partial': partial_count,
                'untrusted': untrusted_count
            }
        }
        
        logger.info(f"Rebuild complete: {summary}")
        return summary
    
    @staticmethod
    def _verify_chain_of_trust(volumes: List[Dict]) -> bool:
        """Check the signed body, never unsigned envelope hints."""
        try:
            ordered = sorted(volumes, key=lambda c: c['tape_sequence']['volume_number'])
            members = [c['tape_barcode'] for c in ordered]
            if not members or len(set(members)) != len(members):
                return False
            for i, current in enumerate(ordered):
                seq = current['tape_sequence']
                last = i == len(ordered) - 1
                if any(current.get(k) != ordered[0].get(k)
                       for k in ('backup_set_id', 'run_id', 'job_id', 'sources', 'compression', 'encryption')):
                    return False
                if current['security']['public_key'] != ordered[0]['security']['public_key']:
                    return False
                if (seq['volume_number'] != i + 1 or seq['final'] is not last
                        or seq['members'] != (members if last else None)
                        or seq['total_volumes'] != (len(members) if last else None)
                        or seq['prev_tape'] != (members[i-1] if i else None)
                        or current['chain_of_trust']['previous_catalog_hash'] != (
                            ordered[i-1]['security']['catalog_hash'] if i else None)):
                    return False
            return True
        except (KeyError, TypeError, ValueError):
            return False

    def _validated_runs(self):
        """Reject a broken run as a unit without losing independent jobs on that tape."""
        runs, accepted, rejected = {}, [], set()
        for raw in self.discovered_catalogs:
            cat = {k: v for k, v in raw.items() if k not in
                   ('_trust_level', '_verification_message', '_catalog_file')}
            barcode = cat.get('tape_barcode')
            if not barcode or not verify_catalog(cat, trusted_public_keys=self.trusted_public_keys)[0]:
                rejected.add(barcode or 'unknown')
                continue
            if cat.get('version') == '2.0':
                if not isinstance(cat.get('run_id'), str) or not cat['run_id'] or not cat.get('backup_set_id'):
                    rejected.add(barcode)
                    continue
                signer_id = self._derive_signer_id(cat)
                runs.setdefault((signer_id, cat['backup_set_id'], cat['run_id']), []).append(cat)
            else:
                if not cat.get('backup_set_id'):
                    rejected.add(barcode)
                    continue
                # A legacy signature authenticates one catalog, never set completeness.
                accepted.append([cat])
        for group in runs.values():
            if self._verify_chain_of_trust(group):
                accepted.append(group)
            else:
                rejected.update(c['tape_barcode'] for c in group)
        accepted.sort(
            key=lambda g: (
                str(g[0].get('created_at') or ''),
                int(g[0].get('job_id') or 0),
                str(g[0].get('run_id') or ''),
                str(g[0].get('tape_barcode') or ''),
            )
        )
        return accepted, rejected

    @staticmethod
    def missing_dependencies(groups, db=None):
        # Only a verified reference to matching bytes in the same backup set
        # can satisfy a skipped incremental file. Never infer it from job IDs.
        available = {(cat['backup_set_id'], item.get('path'), item.get('checksum'))
                     for group in groups for cat in group for item in cat.get('files', [])}
        if db is not None and hasattr(db, '_get_conn'):
            set_ids = {cat['backup_set_id'] for group in groups for cat in group if cat.get('backup_set_id')}
            if set_ids:
                try:
                    conn = db._get_conn()
                    placeholders = ','.join('?' for _ in set_ids)
                    rows = conn.execute(
                        f"SELECT backup_set_id, file_path, file_path_on_tape, checksum FROM archived_files WHERE backup_set_id IN ({placeholders})",
                        tuple(set_ids),
                    ).fetchall()
                    for row in rows:
                        bs_id, fp, fpt, csum = row[0], row[1], row[2], row[3]
                        if fp:
                            available.add((bs_id, fp, csum))
                        if fpt:
                            available.add((bs_id, fpt, csum))
                except Exception as db_err:
                    logger.warning(f"Could not query existing archived_files for dependencies: {db_err}")
        return [{'run_id': cat['run_id'], 'path': ref['path']}
                for group in groups for cat in group for ref in cat.get('inherited_files', [])
                if (cat['backup_set_id'], ref['path'], ref['checksum']) not in available]

    def import_to_database(self, allow_untrusted: bool = False, discovery_token: Optional[str] = None) -> int:
        """
        Import each authenticated run transactionally with strict foreign-key enforcement.
        Creates backup_sets, offline catalog-only tapes (preserving real inventory), and
        provenance-mapped imported jobs before inserting archived_files rows.
        Never erase unrelated history or merge distinct runs sharing source job IDs.
        """
        if discovery_token is not None and (not self.discovery_token or discovery_token != self.discovery_token):
            raise ValueError("Discovery snapshot has changed since rebuild; re-scan tapes before importing")

        groups, rejected = self._validated_runs()
        if rejected and not allow_untrusted:
            logger.warning(f"Skipping {len(rejected)} rejected tape(s) during catalog import: {sorted(rejected)}")
        incomplete_entries = self.missing_dependencies(groups, db=self.db)
        incomplete = {entry['run_id'] for entry in incomplete_entries}
        stats = {
            'created': 0,
            'matched': 0,
            'rejected': len(rejected),
            'incomplete': len(incomplete),
        }
        total = 0

        for group in groups:
            signer_id, set_id, run_id, legacy_mode = self._derive_run_identity(group[0])
            if group[0].get('run_id') in incomplete:
                continue

            # Pre-validate all members before opening database writes
            for catalog in group:
                for item in catalog.get('files', []):
                    name = item.get('file_path') or item.get('path') or item.get('file_path_on_tape')
                    stored = item.get('file_path_on_tape') or name
                    if not name or Path(stored).is_absolute() or '..' in Path(stored).parts:
                        raise ValueError("Invalid archive path")
                    if not item.get('checksum') and catalog.get('version') == '2.0':
                        raise ValueError("Missing recovery checksum")

            fingerprint = self._group_fingerprint(group)
            source_id = int(group[0].get('job_id') or 0)
            sources = group[0].get('sources', [])
            enc_meta = group[0].get('encryption') or {}
            enc_alg = enc_meta.get('algorithm') or ('aes-256-gcm' if enc_meta.get('enabled') else 'none')
            enc_mode = enc_meta.get('mode') or ('software' if enc_meta.get('enabled') else 'none')
            compression = group[0].get('compression') or 'none'
            backup_mode = group[0].get('backup_mode') or 'full'
            source_root = ''
            if isinstance(sources, list) and sources:
                first_src = sources[0]
                if isinstance(first_src, str):
                    source_root = first_src
                elif isinstance(first_src, dict):
                    source_root = str(first_src.get('path') or '')

            group_barcodes = []
            for cat in sorted(
                group,
                key=lambda c: int((c.get('tape_sequence') or {}).get('volume_number', 1) or 1),
            ):
                if cat['tape_barcode'] not in group_barcodes:
                    group_barcodes.append(cat['tape_barcode'])

            group_created = 0
            group_matched = 0
            with self.db.batch_transaction(enforce_foreign_keys=True) as conn:
                # 1. Parent backup set (never overwrite existing sources)
                conn.execute(
                    "INSERT OR IGNORE INTO backup_sets (id, sources) VALUES (?, ?)",
                    (set_id, json.dumps(sources)),
                )

                # 2. Parent tapes: preserve existing inventory metadata; catalog-only tapes are offline/unknown slot
                for barcode in group_barcodes:
                    existing_tape = conn.execute(
                        "SELECT barcode FROM tapes WHERE barcode = ?",
                        (barcode,),
                    ).fetchone()
                    if existing_tape is None:
                        alias = (
                            self.db._generate_tape_alias(barcode)
                            if hasattr(self.db, '_generate_tape_alias')
                            else barcode
                        )
                        conn.execute(
                            """
                            INSERT INTO tapes (barcode, slot, status, trust_status, alias)
                            VALUES (?, NULL, 'offline', 'trusted', ?)
                            """,
                            (barcode, alias),
                        )

                # 3. Map (signer_key_id, backup_set_id, run_id) -> dedicated local job row
                mapped = conn.execute(
                    """
                    SELECT local_job_id, content_fingerprint
                    FROM recovered_catalog_runs
                    WHERE signer_key_id = ? AND backup_set_id = ? AND run_id = ?
                    """,
                    (signer_id, set_id, run_id),
                ).fetchone()

                if mapped is not None:
                    if mapped['content_fingerprint'] != fingerprint:
                        stats['rejected'] += 1
                        raise ValueError(
                            f"Conflicting catalog fingerprint for run {run_id} in backup set {set_id}"
                        )
                    local_job_id = int(mapped['local_job_id'])
                else:
                    total_files = sum(len(cat.get('files', [])) for cat in group)
                    total_bytes = sum(
                        int(it.get('file_size', it.get('size', 0)) or 0)
                        for cat in group
                        for it in (cat.get('files') or [])
                    )
                    cur = conn.execute(
                        """
                        INSERT INTO jobs
                        (name, job_type, smb_path, source_job_id, tapes, verify,
                         compression, encryption, backup_mode, backup_set_id, backup_type,
                         status, status_message, total_files, total_size, files_written, bytes_written,
                         is_imported, imported_signer_key_id, imported_run_id, imported_fingerprint)
                        VALUES (?, 'backup', ?, ?, ?, 1, ?, ?, ?, ?, ?, 'completed', ?, ?, ?, ?, ?, 1, ?, ?, ?)
                        """,
                        (
                            f"Imported: {group[0].get('job_name') or set_id}",
                            source_root,
                            source_id,
                            json.dumps(group_barcodes),
                            compression,
                            enc_mode,
                            backup_mode,
                            set_id,
                            backup_mode,
                            f"Imported verified catalog run {run_id} (source job #{source_id})",
                            total_files,
                            total_bytes,
                            total_files,
                            total_bytes,
                            signer_id,
                            run_id,
                            fingerprint,
                        ),
                    )
                    local_job_id = int(cur.lastrowid)
                    conn.execute(
                        """
                        INSERT INTO recovered_catalog_runs
                        (signer_key_id, backup_set_id, run_id, content_fingerprint,
                         local_job_id, source_job_id, legacy_mode)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (signer_id, set_id, run_id, fingerprint, local_job_id, source_id, 1 if legacy_mode else 0),
                    )

                # 4. Snapshot metadata for topology/history continuity
                existing_snap = conn.execute(
                    "SELECT id FROM backup_snapshots WHERE backup_set_id = ? AND job_id = ?",
                    (set_id, local_job_id),
                ).fetchone()
                if existing_snap is None:
                    snap_files = sum(len(cat.get('files', [])) for cat in group)
                    snap_bytes = sum(
                        int(it.get('file_size', it.get('size', 0)) or 0)
                        for cat in group
                        for it in (cat.get('files') or [])
                    )
                    tape_map = {
                        cat['tape_barcode']: {
                            'total_bytes': sum(
                                int(it.get('file_size', it.get('size', 0)) or 0)
                                for it in (cat.get('files') or [])
                            ),
                            'volume_number': (cat.get('tape_sequence') or {}).get('volume_number', 1),
                        }
                        for cat in group
                    }
                    conn.execute(
                        """
                        INSERT INTO backup_snapshots
                        (backup_set_id, job_id, manifest_path, total_files, total_bytes, tape_map)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (set_id, local_job_id, f"catalog_run:{run_id}", snap_files, snap_bytes, json.dumps(tape_map)),
                    )

                # 5. Archived file children referencing verified local_job_id & parent tape_barcode
                for catalog in group:
                    barcode = catalog['tape_barcode']
                    cat_comp = catalog.get('compression') or 'none'
                    cat_enc = bool((catalog.get('encryption') or {}).get('enabled'))
                    for item in catalog.get('files', []):
                        name = item.get('file_path') or item.get('path') or item.get('file_path_on_tape')
                        stored = item.get('file_path_on_tape') or name
                        prior = conn.execute(
                            """
                            SELECT checksum FROM archived_files
                            WHERE tape_barcode = ? AND file_path_on_tape = ? AND job_id = ? AND backup_set_id = ?
                            """,
                            (barcode, stored, local_job_id, set_id),
                        ).fetchone()
                        if prior is not None:
                            if prior[0] != item.get('checksum'):
                                raise ValueError("Conflicting archived content")
                            group_matched += 1
                            continue
                        is_enc = 1 if (item.get('is_encrypted') or cat_enc) else 0
                        raw_mode = item.get('file_mode')
                        if raw_mode is None:
                            raw_mode = item.get('mode')
                        file_mode = int(raw_mode) if raw_mode is not None and not isinstance(raw_mode, bool) else None
                        conn.execute(
                            """
                            INSERT INTO archived_files
                            (job_id, file_path, file_name, file_extension, file_size, file_mtime,
                             checksum, checksum_algorithm, checksum_xxhash64,
                             tape_barcode, file_path_on_tape, tape_position, is_encrypted,
                             backup_set_id, compression, encryption_algorithm, catalog_run, source_job_id,
                             file_mode, bundle_path, bundle_member_offset, bundle_member_length, hardware_key_id)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                local_job_id,
                                name,
                                os.path.basename(name),
                                os.path.splitext(name)[1].lower() if '.' in os.path.basename(name) else '',
                                item.get('file_size', item.get('size', 0)),
                                item.get('file_mtime') or item.get('mtime') or item.get('date'),
                                item.get('checksum'),
                                item.get('checksum_algorithm') or catalog.get('checksum_algorithm') or 'sha256',
                                item.get('checksum_xxhash64') or item.get('xxhash64'),
                                barcode,
                                stored,
                                item.get('tape_position'),
                                is_enc,
                                set_id,
                                item.get('compression') or cat_comp,
                                enc_alg if is_enc else 'none',
                                catalog.get('run_id') or run_id,
                                source_id,
                                file_mode,
                                item.get('bundle_path'),
                                item.get('bundle_member_offset'),
                                item.get('bundle_member_length'),
                                item.get('hardware_key_id') or (catalog.get('encryption') or {}).get('key_id'),
                            ),
                        )
                        group_created += 1

            stats['created'] += group_created
            stats['matched'] += group_matched
            total += group_created + group_matched

        self.last_import_stats = stats
        return total
