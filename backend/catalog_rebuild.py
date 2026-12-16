"""
Catalog rebuild engine.
Scans tapes and reconstructs the database from embedded catalogs.
"""
import json
import logging
import os
from typing import Dict, List, Optional, Tuple
from pathlib import Path
from backend.catalog_security import verify_catalog, get_trust_level

logger = logging.getLogger(__name__)


class CatalogRebuildEngine:
    """Rebuilds database catalog from tape metadata."""
    
    def __init__(self, db, tape_controller):
        self.db = db
        self.tape_controller = tape_controller
        self.discovered_catalogs = []
        self.trust_results = {}

    @staticmethod
    def _combine_trust_levels(levels: List[str]) -> str:
        """Return worst trust level across multiple catalogs on a tape."""
        if not levels:
            return 'partial'
        if 'untrusted' in levels:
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
        mounted = False
        owner_id = f"catalog_scan:{tape_barcode}"
        existing_res = drive_reservations.get_reservation(0)
        acquired_here = False
        if not (existing_res and existing_res.get('owner_type') in ('recovery_rebuild', 'recovery_scan')):
            acquired_here, busy_reason = drive_reservations.acquire(0, "catalog_scan", owner_id, detail=tape_barcode)
            if not acquired_here:
                logger.warning(f"Skipping catalog scan for {tape_barcode}: {busy_reason}")
                return []

        try:
            logger.info(f"Scanning tape {tape_barcode} for catalogs")
            
            success, mount_point = self.tape_controller.load_and_mount_tape(tape_barcode)
            if not success:
                logger.error(f"Failed to mount tape {tape_barcode}: {mount_point}")
                return []
            mounted = True

            mount_root = Path(mount_point)
            catalog_paths: List[Path] = []
            catalogs_dir = mount_root / "FOSSILSAFE_CATALOGS"
            if catalogs_dir.is_dir():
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
                is_valid, message = verify_catalog(data)
                trust_level = get_trust_level(data)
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
            if legacy_path.exists():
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
                    self.tape_controller.unmount_tape(tape_barcode)
                except Exception as unmount_err:
                    logger.warning(f"Failed to unmount tape {tape_barcode}: {unmount_err}")
            if acquired_here:
                drive_reservations.release(0, owner_id)
    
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
        
        # Group by backup sets
        backup_sets = {}
        for catalog in self.discovered_catalogs:
            backup_set_id = catalog.get('backup_set_id')
            if backup_set_id not in backup_sets:
                backup_sets[backup_set_id] = []
            backup_sets[backup_set_id].append(catalog)
        
        # Verify chain of trust for multi-volume sets
        for backup_set_id, catalogs in backup_sets.items():
            if len(catalogs) > 1:
                self._verify_chain_of_trust(catalogs)
        
        # Calculate statistics
        total_files = sum(cat.get('total_files', 0) for cat in self.discovered_catalogs)
        total_bytes = sum(cat.get('total_bytes', 0) for cat in self.discovered_catalogs)
        
        trusted_count = sum(1 for r in self.trust_results.values() if r['trust_level'] == 'trusted')
        partial_count = sum(1 for r in self.trust_results.values() if r['trust_level'] == 'partial')
        untrusted_count = sum(1 for r in self.trust_results.values() if r['trust_level'] == 'untrusted')
        
        summary = {
            'tapes_scanned': len(tape_barcodes),
            'catalogs_found': len(self.discovered_catalogs),
            'backup_sets': len(backup_sets),
            'total_files': total_files,
            'total_bytes': total_bytes,
            'trust_summary': {
                'trusted': trusted_count,
                'partial': partial_count,
                'untrusted': untrusted_count
            }
        }
        
        logger.info(f"Rebuild complete: {summary}")
        return summary
    
    def _verify_chain_of_trust(self, catalogs: List[Dict]) -> bool:
        """Verify chain of trust across multi-volume set."""
        # Sort by volume number
        sorted_catalogs = sorted(catalogs, key=lambda c: c.get('tape_sequence', {}).get('volume_number', 0))
        
        for i in range(1, len(sorted_catalogs)):
            current = sorted_catalogs[i]
            previous = sorted_catalogs[i-1]
            
            current_chain = current.get('security', {}).get('chain_of_trust', {})
            prev_hash = current_chain.get('previous_catalog_hash', '')
            
            # Calculate hash of previous catalog
            prev_security = previous.get('security', {})
            expected_hash = prev_security.get('catalog_hash', '')
            
            if prev_hash and prev_hash != expected_hash:
                logger.warning(f"Chain of trust broken between volumes {i} and {i+1}")
                return False
        
        logger.info(f"Chain of trust verified for {len(catalogs)} volumes")
        return True
    
    def import_to_database(self, allow_untrusted: bool = False) -> int:
        """
        Import discovered catalogs into database.
        Skips tampered/forged ('untrusted') catalogs unless allow_untrusted=True.
        
        Returns:
            Number of files imported
        """
        if not self.discovered_catalogs:
            logger.warning("No catalogs to import")
            return 0
        
        total_imported = 0
        cleared_tapes = set()
        
        for catalog in self.discovered_catalogs:
            trust_level = catalog.get('_trust_level') or get_trust_level(catalog)
            if trust_level == 'untrusted' and not allow_untrusted:
                logger.warning(
                    f"Skipping untrusted catalog {catalog.get('_catalog_file', 'unknown')} "
                    f"on tape {catalog.get('tape_barcode')}"
                )
                continue

            try:
                backup_set_id = catalog['backup_set_id']
                job_id = catalog.get('job_id', 0)
                sources = catalog.get('sources', [])
                tape_barcode = catalog.get('tape_barcode', '')
                catalog_encrypted = bool((catalog.get('encryption') or {}).get('enabled'))

                with self.db.batch_transaction() as conn:
                    # Replace prior rebuilt entries for this tape once per import cycle
                    if tape_barcode and tape_barcode not in cleared_tapes:
                        conn.execute("DELETE FROM archived_files WHERE tape_barcode = ?", (tape_barcode,))
                        cleared_tapes.add(tape_barcode)

                    # Upsert backup set within the same transaction (avoid premature commit)
                    conn.execute(
                        """
                        INSERT INTO backup_sets (id, sources)
                        VALUES (?, ?)
                        ON CONFLICT(id) DO UPDATE SET sources = excluded.sources
                        """,
                        (backup_set_id, json.dumps(sources)),
                    )

                    # Add files (supporting both legacy and DB column key aliases)
                    imported_this_catalog = 0
                    for file_entry in catalog.get('files', []):
                        file_path = file_entry.get('file_path') or file_entry.get('path') or file_entry.get('file_path_on_tape') or ''
                        if not file_path:
                            continue
                        file_name = os.path.basename(file_path)
                        file_ext = os.path.splitext(file_name)[1].lower() if '.' in file_name else ''
                        file_size = file_entry.get('file_size') if file_entry.get('file_size') is not None else file_entry.get('size', 0)
                        file_mtime = file_entry.get('file_mtime') or file_entry.get('mtime') or file_entry.get('date')
                        file_path_on_tape = file_entry.get('file_path_on_tape') or file_path
                        is_encrypted = 1 if (file_entry.get('is_encrypted') or catalog_encrypted) else 0
                        conn.execute("""
                            INSERT OR IGNORE INTO archived_files 
                            (job_id, file_path, file_name, file_extension, file_size, file_mtime,
                             checksum, tape_barcode, file_path_on_tape, tape_position, is_encrypted, backup_set_id)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """, (
                            job_id,
                            file_path,
                            file_name,
                            file_ext,
                            file_size,
                            file_mtime,
                            file_entry.get('checksum', ''),
                            tape_barcode,
                            file_path_on_tape,
                            file_entry.get('tape_position'),
                            is_encrypted,
                            backup_set_id
                        ))
                        imported_this_catalog += 1

                total_imported += imported_this_catalog
                logger.info(f"Imported {imported_this_catalog} files from tape {catalog.get('tape_barcode')}")

            except Exception as e:
                logger.exception(f"Failed to import catalog: {e}")
        
        return total_imported
