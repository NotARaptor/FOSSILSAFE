"""Tests for offline PDF/CSV reports and printable Code-39 LTO barcode labels."""

import os
import re
import pytest

from flask import Flask
from backend.database import Database
from backend.routes.jobs import jobs_bp
from backend.routes.tapes import tapes_bp
from backend.routes.verification import verification_bp
from backend.utils.pdf_reports import (
    decode_code39_bars,
    encode_code39_bars,
    expand_barcode_spec,
    format_report_csv,
    generate_barcode_labels_pdf,
    generate_job_report_pdf,
    generate_tape_manifest_pdf,
    generate_verification_report_pdf,
    sanitize_csv_cell,
    validate_lto_barcode,
)


def _assert_valid_pdf(pdf_bytes: bytes, min_pages: int = 1):
    assert pdf_bytes.startswith(b"%PDF-1.4\n")
    assert pdf_bytes.rstrip().endswith(b"%%EOF")
    assert b"/Type /Catalog" in pdf_bytes
    assert b"/Type /Pages" in pdf_bytes
    assert b"xref\n" in pdf_bytes
    assert b"startxref\n" in pdf_bytes
    m = re.search(rb"/Count (\d+)", pdf_bytes)
    assert m is not None
    assert int(m.group(1)) >= min_pages
    # Ensure zero external network URLs or font fetches.
    assert b"http://" not in pdf_bytes
    assert b"https://" not in pdf_bytes


@pytest.mark.parametrize(
    "barcode",
    ["FS0001L8", "HDT041L6", "XA0005L6", "ABC123M8", "XYZ789M9", "CLN119CU", "000001L5"],
)
def test_code39_roundtrip_decode_and_validation(barcode):
    assert validate_lto_barcode(barcode.lower()) == barcode
    elements = encode_code39_bars(barcode, include_guards=True)
    # Every narrow/wide width must be 1 or 3.
    assert all(w in (1, 3) for _, w in elements)
    assert decode_code39_bars(elements) == barcode


@pytest.mark.parametrize(
    "bad",
    ["", "TOO_SHORT", "12345678L8", "FS0001L0", "FS00*1L8", "FS0001ZZ", "fs 001L8"],
)
def test_invalid_lto_barcodes_rejected(bad):
    with pytest.raises(ValueError):
        validate_lto_barcode(bad)


def test_expand_barcode_spec_sequential_and_limits():
    codes = expand_barcode_spec(prefix="AB", start=1, count=5, media_suffix="L8")
    assert codes == ["AB0001L8", "AB0002L8", "AB0003L8", "AB0004L8", "AB0005L8"]
    with pytest.raises(ValueError):
        expand_barcode_spec(prefix="AB", start=9998, count=5, media_suffix="L8")
    with pytest.raises(ValueError):
        expand_barcode_spec(prefix="AB", start=1, count=601, media_suffix="L8")


@pytest.mark.parametrize("layout,per_page", [("avery_5160", 30), ("a4_grid", 30), ("letter_grid", 10)])
def test_barcode_labels_pdf_layouts_and_pagination(layout, per_page):
    codes = expand_barcode_spec(prefix="FS", start=1, count=per_page + 2, media_suffix="L8")
    pdf_color = generate_barcode_labels_pdf(codes, layout=layout, color_coded=True)
    _assert_valid_pdf(pdf_color, min_pages=2)
    pdf_mono = generate_barcode_labels_pdf(codes[:2], layout=layout, color_coded=False)
    _assert_valid_pdf(pdf_mono, min_pages=1)


def test_job_tape_verification_reports_unicode_and_pagination():
    many_files = [
        {
            "file_path": f"/archive/clip_{i:03d}_über_long_{'x' * 90}.mov",
            "tape_barcode": "HDT041L6",
            "file_size": 1024 * (i + 1),
            "checksum_algorithm": "sha256+xxhash64",
            "checksum": "a" * 64,
        }
        for i in range(95)
    ]
    job_pdf = generate_job_report_pdf(
        {"id": 7, "name": "Quarterly Archive", "status": "completed", "tapes": ["HDT041L6"], "checksum_algorithm": "sha256+xxhash64"},
        many_files,
        verification={"status": "verified"},
    )
    _assert_valid_pdf(job_pdf, min_pages=2)

    tape_pdf = generate_tape_manifest_pdf(
        {"barcode": "HDT041L6", "status": "available", "capacity_bytes": 2500 * 10**9},
        many_files[:40],
        catalogs=[{"run_id": "r1"}],
    )
    _assert_valid_pdf(tape_pdf, min_pages=1)

    ver_pdf = generate_verification_report_pdf(
        {"id": 3, "status": "warning", "tape_barcode": "HDT041L6", "files_verified": 10, "files_unverified": 1},
        details=[{"file_path": "café/file.bin", "status": "verified", "checksum_algorithm": "sha256"}],
    )
    _assert_valid_pdf(ver_pdf, min_pages=1)


def test_csv_formula_injection_neutralized():
    assert sanitize_csv_cell("=CMD|' /C calc'!A0").startswith("%3D")
    assert sanitize_csv_cell("+1+2").startswith("%2B")
    assert sanitize_csv_cell("-2+3").startswith("%2D")
    assert sanitize_csv_cell("@SUM(A1:A2)").startswith("%40")
    assert "%0A" in sanitize_csv_cell("a\nb")
    csv_out = format_report_csv(["path", "note"], [["=evil()", "ok"]])
    assert csv_out.splitlines()[1].startswith("%3Devil()")


def test_report_and_barcode_routes(tmp_path, monkeypatch):
    db = Database(str(tmp_path / "reports.db"))
    job_id = db.create_job(name="PDF Job", job_type="backup", source_path="/src", tapes=["FS0001L8"])
    db.update_tape_inventory([{"barcode": "FS0001L8", "slot": 1, "location_type": "slot", "status": "available"}])
    db.add_archived_file(job_id=job_id, tape_barcode="FS0001L8", file_path="=formula.txt", file_size=12, checksum="b" * 64)
    report_id = db.add_verification_report({"job_id": job_id, "tape_barcode": "FS0001L8", "files_checked": 1, "files_verified": 1})

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["db"] = db
    app.db = db

    # Bypass require_role session check cleanly for isolated route test.
    from flask import g
    from types import SimpleNamespace

    @app.before_request
    def _auth():
        g.session = SimpleNamespace(user_id=1, username="admin", role="admin", token="sess-tok")
        g.current_user = {"id": 1, "username": "admin", "role": "admin"}

    app.register_blueprint(jobs_bp)
    app.register_blueprint(tapes_bp)
    app.register_blueprint(verification_bp, url_prefix="/api/verification")

    client = app.test_client()
    r1 = client.get(f"/api/jobs/{job_id}/report.pdf")
    assert r1.status_code == 200
    assert r1.headers["Content-Type"] == "application/pdf"
    assert r1.headers["X-Content-Type-Options"] == "nosniff"
    _assert_valid_pdf(r1.data)

    r2 = client.get(f"/api/jobs/{job_id}/report.csv")
    assert r2.status_code == 200
    assert b"%3Dformula.txt" in r2.data

    r3 = client.get("/api/tapes/FS0001L8/manifest.pdf")
    assert r3.status_code == 200
    _assert_valid_pdf(r3.data)

    r4 = client.get("/api/tapes/FS0001L8/manifest.csv")
    assert r4.status_code == 200
    assert b"%3Dformula.txt" in r4.data

    r5 = client.get(f"/api/verification/reports/{report_id}/report.pdf")
    assert r5.status_code == 200
    _assert_valid_pdf(r5.data)

    r6 = client.post("/api/tapes/barcodes/pdf", json={"barcodes": ["FS0001L8", "CLN001CU"], "layout": "a4_grid"})
    assert r6.status_code == 200
    _assert_valid_pdf(r6.data)

    r_bad = client.post("/api/tapes/barcodes/pdf", json={"barcodes": ["INVALID!"]})
    assert r_bad.status_code == 400

    barcode_range = {"prefix": "FS", "count": 2}
    assert client.post("/api/tapes/barcodes/pdf", json=barcode_range).status_code == 400
    for suffix in ("L5", "L9"):
        response = client.post("/api/tapes/barcodes/pdf", json={**barcode_range, "media_suffix": suffix})
        assert response.status_code == 200
        _assert_valid_pdf(response.data)
