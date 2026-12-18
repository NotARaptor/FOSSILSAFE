import unittest
import os
import tempfile
import sqlite3
from backend.database import Database
from backend.services.metrics_service import MetricsService

class TestMetricsServiceFix(unittest.TestCase):
    def setUp(self):
        self.db_fd, self.db_path = tempfile.mkstemp()
        os.close(self.db_fd)
        self.db = Database(self.db_path)
        
        # Ensure archived_files table exists (it should be created by Database init)
        # Insert sample data
        self.db.execute("""
            INSERT INTO archived_files 
            (tape_barcode, file_path, file_size)
            VALUES 
            ('TAPE1', '/path/to/file1', 100),
            ('TAPE1', '/path/to/file2', 200),
            (NULL, '/path/to/pending', 50)
        """)
        self.db.commit()
        
        self.metrics_service = MetricsService(self.db)

    def tearDown(self):
        self.db.close()
        os.unlink(self.db_path)

    def test_get_data_written_bytes(self):
        """Verify _get_data_written_bytes sums file_size from archived_files correctly."""
        # Expected: 100 + 200 = 300. The file with NULL tape_barcode should be ignored based on WHERE clause.
        total_bytes = self.metrics_service._get_data_written_bytes()
        self.assertEqual(total_bytes, 300)

    def test_tape_state_mapping_and_histogram_monotonicity(self):
        """Verify tape status mapping excludes placeholders and latency buckets match _count past 1000 samples."""
        self.db.execute(
            "INSERT INTO tapes (barcode, slot, status) VALUES (?, ?, ?)",
            ("AV01L6", "slot_1", "available"),
        )
        self.db.execute(
            "INSERT INTO tapes (barcode, slot, status) VALUES (?, ?, ?)",
            ("LD02L6", "drive_0", "in_use"),
        )
        self.db.execute(
            "INSERT INTO tapes (barcode, slot, status) VALUES (?, ?, ?)",
            ("OF03L6", "slot_3", "offline"),
        )
        self.db.execute(
            "INSERT INTO tapes (barcode, slot, status) VALUES (?, ?, ?)",
            ("ER04L6", "slot_4", "error"),
        )
        self.db.execute(
            "INSERT INTO tapes (barcode, slot, status) VALUES (?, ?, ?)",
            ("__EMPTY__", "slot_5", "empty"),
        )
        self.db.commit()

        for _ in range(1005):
            self.metrics_service.record_api_timing(0.02)

        prom = self.metrics_service.get_prometheus_metrics()
        self.assertIn('fossilsafe_tapes_total{status="online"} 2', prom)
        self.assertIn('fossilsafe_tapes_total{status="offline"} 1', prom)
        self.assertIn('fossilsafe_tapes_total{status="error"} 1', prom)
        self.assertIn('fossilsafe_api_latency_seconds_bucket{le="+Inf"} 1005', prom)
        self.assertIn('fossilsafe_api_latency_seconds_count 1005', prom)
        self.assertIn('fossilsafe_ltfs_dumps_count ', prom)
        self.assertIn('fossilsafe_ltfs_dumps_bytes ', prom)

    def test_ltfs_dump_metrics_exposed_in_json_and_prometheus(self):
        with tempfile.TemporaryDirectory() as td:
            dump = os.path.join(td, "ltfs_10WT161036_2026_1217_062917_f.dmp")
            with open(dump, "wb") as f:
                f.write(b"D" * 4096)
            orig_tempdir = tempfile.tempdir
            try:
                tempfile.tempdir = td
                metrics = self.metrics_service.get_metrics()
                self.assertEqual(metrics["resources"]["ltfs_dump_count"], 1)
                self.assertEqual(metrics["resources"]["ltfs_dump_bytes"], 4096)
                prom = self.metrics_service.get_prometheus_metrics()
                self.assertIn("fossilsafe_ltfs_dumps_count 1", prom)
                self.assertIn("fossilsafe_ltfs_dumps_bytes 4096", prom)
            finally:
                tempfile.tempdir = orig_tempdir

if __name__ == '__main__':
    unittest.main()
