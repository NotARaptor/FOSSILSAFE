"""Pure-Python offline PDF 1.4 reports and LTO Code 39 barcode label generator.

Generates self-contained PDFs using built-in Type1 fonts (Helvetica, Courier)
with zero network requests or external font files.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# LTO barcode: 6-character alphanumeric VOLSER + media ID suffix (L1-L9, M8/M9, CU).
LTO_BARCODE_RE = re.compile(r"^[A-Z0-9]{6}(L[1-9]|M[89]|CU)$")

# Standard Code 39 patterns: 9 elements per character (bar, space, bar, space, ...),
# 'n' = narrow (1 unit), 'w' = wide (3 units). Exactly 3 wide elements per char.
CODE39_PATTERNS: Dict[str, str] = {
    "0": "nnnwwnwnn",
    "1": "wnnwnnnnw",
    "2": "nnwwnnnnw",
    "3": "wnwwnnnnn",
    "4": "nnnwwnnnw",
    "5": "wnnwwnnnn",
    "6": "nnwwwnnnn",
    "7": "nnnwnnwnw",
    "8": "wnnwnnwnn",
    "9": "nnwwnnwnn",
    "A": "wnnnnwnnw",
    "B": "nnwnnwnnw",
    "C": "wnwnnwnnn",
    "D": "nnnnwwnnw",
    "E": "wnnnwwnnn",
    "F": "nnwnwwnnn",
    "G": "nnnnnwwnw",
    "H": "wnnnnwwnn",
    "I": "nnwnnwwnn",
    "J": "nnnnwwwnn",
    "K": "wnnnnnnww",
    "L": "nnwnnnnww",
    "M": "wnwnnnnwn",
    "N": "nnnnwnnww",
    "O": "wnnnwnnwn",
    "P": "nnwnwnnwn",
    "Q": "nnnnnnwww",
    "R": "wnnnnnwwn",
    "S": "nnwnnnwwn",
    "T": "nnnnwnwwn",
    "U": "wwnnnnnnw",
    "V": "nwwnnnnnw",
    "W": "wwwnnnnnn",
    "X": "nwnnwnnnw",
    "Y": "wwnnwnnnn",
    "Z": "nwwnwnnnn",
    "-": "nwnnnnwnw",
    ".": "wwnnnnwnn",
    " ": "nwwnnnwnn",
    "$": "nwnwnwnnn",
    "/": "nwnwnnnwn",
    "+": "nwnnnwnwn",
    "%": "nnnwnwnwn",
    "*": "nwnnwnwnn",
}

_CODE39_REVERSE: Dict[str, str] = {v: k for k, v in CODE39_PATTERNS.items()}

# Standard LTO color-coded digit palette (RGB floats 0..1).
LTO_DIGIT_COLORS: Dict[str, Tuple[float, float, float]] = {
    "0": (0.58, 0.25, 0.65),  # purple
    "1": (0.95, 0.80, 0.15),  # yellow
    "2": (0.45, 0.78, 0.35),  # light green
    "3": (0.18, 0.52, 0.85),  # blue
    "4": (0.55, 0.57, 0.60),  # gray
    "5": (0.95, 0.50, 0.12),  # orange
    "6": (0.92, 0.42, 0.62),  # pink
    "7": (0.12, 0.55, 0.30),  # green
    "8": (0.18, 0.30, 0.58),  # dark blue
    "9": (0.85, 0.20, 0.20),  # red
}

LABEL_LAYOUTS: Dict[str, Dict[str, float]] = {
    "avery_5160": {
        "page_w": 612.0,   # US Letter 8.5 in
        "page_h": 792.0,   # 11 in
        "margin_x": 13.5,  # 0.1875 in
        "margin_top": 36.0,  # 0.5 in
        "cols": 3,
        "rows": 10,
        "label_w": 189.0,  # 2.625 in
        "label_h": 72.0,   # 1.0 in
        "gap_x": 9.0,      # 0.125 in
        "gap_y": 0.0,
    },
    "a4_grid": {
        "page_w": 595.28,  # A4 210 mm
        "page_h": 841.89,  # 297 mm
        "margin_x": 20.0,
        "margin_top": 36.0,
        "cols": 3,
        "rows": 10,
        "label_w": 175.0,
        "label_h": 75.0,
        "gap_x": 15.14,
        "gap_y": 2.0,
    },
    "letter_grid": {
        "page_w": 612.0,
        "page_h": 792.0,
        "margin_x": 36.0,
        "margin_top": 36.0,
        "cols": 2,
        "rows": 5,
        "label_w": 258.0,
        "label_h": 132.0,
        "gap_x": 24.0,
        "gap_y": 15.0,
    },
}


def sanitize_csv_cell(value: Any) -> str:
    """Reversibly neutralize CSV formula injection and control characters."""
    text = str(value if value is not None else "")
    return "".join(
        f"%{ord(c):02X}"
        if c == "%" or ord(c) < 32 or (i == 0 and c in "=+-@ ")
        else c
        for i, c in enumerate(text)
    )


def format_report_csv(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    """Serialize report rows to RFC 4180 CSV with formula-injection protection."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([sanitize_csv_cell(h) for h in headers])
    for row in rows:
        writer.writerow([sanitize_csv_cell(v) for v in row])
    return buf.getvalue()


def validate_lto_barcode(barcode: str) -> str:
    """Validate an LTO Code 39 barcode string and return normalized uppercase."""
    if not isinstance(barcode, str):
        raise ValueError("Barcode must be a string")
    normalized = barcode.strip().upper()
    if not LTO_BARCODE_RE.match(normalized):
        raise ValueError(
            f"Invalid LTO barcode '{barcode}': expected 6 alphanumeric chars + "
            "media suffix (L1-L9, M8, M9, or CU)"
        )
    return normalized


def expand_barcode_spec(
    barcodes: Optional[Sequence[str]] = None,
    *,
    prefix: Optional[str] = None,
    start: int = 1,
    count: int = 0,
    media_suffix: Optional[str] = None,
) -> List[str]:
    """Validate explicit barcodes or generate a sequential LTO barcode range."""
    if barcodes:
        out = [validate_lto_barcode(b) for b in barcodes]
        if len(out) > 600:
            raise ValueError("Maximum 600 labels per PDF request")
        return out
    if not prefix or count <= 0:
        raise ValueError("Provide a non-empty 'barcodes' list or 'prefix' + positive 'count'")
    if count > 600:
        raise ValueError("Maximum 600 labels per PDF request")
    if not isinstance(media_suffix, str) or not media_suffix.strip():
        raise ValueError("Media suffix is required for sequential barcode labels")
    pfx = prefix.strip().upper()
    sfx = media_suffix.strip().upper()
    if not re.match(r"^[A-Z0-9]{1,5}$", pfx):
        raise ValueError("Prefix must be 1-5 uppercase alphanumeric characters")
    if start < 0:
        raise ValueError("Start index must be non-negative")
    width = 6 - len(pfx)
    max_val = (10 ** width) - 1
    if start + count - 1 > max_val:
        raise ValueError(f"Sequence exceeds {width}-digit range for prefix '{pfx}'")
    return [validate_lto_barcode(f"{pfx}{i:0{width}d}{sfx}") for i in range(start, start + count)]


def encode_code39_bars(text: str, *, include_guards: bool = True) -> List[Tuple[bool, int]]:
    """Encode text into Code 39 (is_bar, module_width) tuples (narrow=1, wide=3)."""
    payload = text.strip().upper()
    if not payload:
        raise ValueError("Code 39 text cannot be empty")
    for ch in payload:
        if ch not in CODE39_PATTERNS or ch == "*":
            raise ValueError(f"Character '{ch}' is not valid in Code 39 payload")
    full = f"*{payload}*" if include_guards else payload
    elements: List[Tuple[bool, int]] = []
    for idx, ch in enumerate(full):
        pattern = CODE39_PATTERNS[ch]
        for pos, sym in enumerate(pattern):
            is_bar = (pos % 2 == 0)
            width = 3 if sym == "w" else 1
            elements.append((is_bar, width))
        if idx < len(full) - 1:
            elements.append((False, 1))  # inter-character narrow space
    return elements


def decode_code39_bars(elements: Sequence[Tuple[bool, int]]) -> str:
    """Decode Code 39 (is_bar, module_width) elements back to payload text."""
    if not elements or (len(elements) + 1) % 10 != 0:
        raise ValueError("Invalid Code 39 element count")
    chars: List[str] = []
    for offset in range(0, len(elements), 10):
        chunk = elements[offset:offset + 9]
        pattern = []
        for pos, (is_bar, width) in enumerate(chunk):
            expected_bar = (pos % 2 == 0)
            if is_bar != expected_bar:
                raise ValueError(f"Unexpected bar/space polarity at index {offset + pos}")
            if width not in (1, 3):
                raise ValueError(f"Invalid module width {width} at index {offset + pos}")
            pattern.append("w" if width == 3 else "n")
        key = "".join(pattern)
        if key not in _CODE39_REVERSE:
            raise ValueError(f"Unknown Code 39 pattern: {key}")
        chars.append(_CODE39_REVERSE[key])
        if offset + 9 < len(elements):
            sep_bar, sep_w = elements[offset + 9]
            if sep_bar or sep_w != 1:
                raise ValueError("Invalid inter-character space")
    raw = "".join(chars)
    if len(raw) < 2 or raw[0] != "*" or raw[-1] != "*":
        raise ValueError("Missing Code 39 start/stop guards")
    return raw[1:-1]


def _pdf_safe_text(value: Any) -> str:
    """Normalize arbitrary Unicode safely into printable ASCII for Type1 fonts."""
    text = str(value if value is not None else "")
    cleaned = text.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    # Decompose accents where possible, then keep printable ASCII.
    decomposed = unicodedata.normalize("NFKD", cleaned)
    ascii_bytes = decomposed.encode("ascii", errors="replace")
    return ascii_bytes.decode("ascii")


def _pdf_escape(text: str) -> str:
    safe = _pdf_safe_text(text)
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _wrap_text(text: str, max_chars: int) -> List[str]:
    safe = _pdf_safe_text(text)
    if len(safe) <= max_chars:
        return [safe]
    lines: List[str] = []
    remaining = safe
    while len(remaining) > max_chars:
        lines.append(remaining[:max_chars])
        remaining = remaining[max_chars:]
    if remaining:
        lines.append(remaining)
    return lines


def _format_bytes(num: Any) -> str:
    try:
        n = float(num or 0)
    except (TypeError, ValueError):
        return "0 B"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if abs(n) < 1024.0 or unit == "PiB":
            return f"{int(n)} B" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024.0
    return f"{n:.2f} PiB"


class _SimplePDFBuilder:
    """Minimal deterministic PDF 1.4 builder with Type1 Helvetica & Courier."""

    def __init__(self, page_w: float = 612.0, page_h: float = 792.0):
        self.page_w = page_w
        self.page_h = page_h
        self.pages: List[List[str]] = []

    def new_page(self) -> List[str]:
        ops: List[str] = []
        self.pages.append(ops)
        return ops

    def draw_text(
        self,
        ops: List[str],
        x: float,
        y: float,
        text: str,
        *,
        font: str = "F1",
        size: float = 9.0,
        rgb: Tuple[float, float, float] = (0.1, 0.1, 0.12),
    ) -> None:
        r, g, b = rgb
        ops.append(
            f"BT /{font} {size:.2f} Tf {r:.3f} {g:.3f} {b:.3f} rg "
            f"{x:.2f} {y:.2f} Td ({_pdf_escape(text)}) Tj ET"
        )

    def draw_rect(
        self,
        ops: List[str],
        x: float,
        y: float,
        w: float,
        h: float,
        *,
        fill_rgb: Optional[Tuple[float, float, float]] = None,
        stroke_rgb: Optional[Tuple[float, float, float]] = None,
        line_w: float = 0.5,
    ) -> None:
        parts = [f"{line_w:.2f} w"]
        if fill_rgb is not None:
            parts.append(f"{fill_rgb[0]:.3f} {fill_rgb[1]:.3f} {fill_rgb[2]:.3f} rg")
        if stroke_rgb is not None:
            parts.append(f"{stroke_rgb[0]:.3f} {stroke_rgb[1]:.3f} {stroke_rgb[2]:.3f} RG")
        parts.append(f"{x:.2f} {y:.2f} {w:.2f} {h:.2f} re")
        if fill_rgb is not None and stroke_rgb is not None:
            parts.append("B")
        elif fill_rgb is not None:
            parts.append("f")
        else:
            parts.append("S")
        ops.append(" ".join(parts))

    def build(self, title: str = "FossilSafe Report") -> bytes:
        if not self.pages:
            self.new_page()

        # Object numbering:
        # 1: Catalog, 2: Pages, 3: F1 Helvetica, 4: F2 Helvetica-Bold, 5: F3 Courier, 6: Info
        # Followed by pairs (content_obj, page_obj) for each page.
        objects: List[bytes] = []

        def add_obj(body: bytes) -> int:
            objects.append(body)
            return len(objects)

        add_obj(b"<< /Type /Catalog /Pages 2 0 R >>")
        add_obj(b"")  # placeholder for Pages
        add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
        add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
        add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>")
        now_pdf = datetime.now(timezone.utc).strftime("D:%Y%m%d%H%M%SZ")
        add_obj(
            f"<< /Title ({_pdf_escape(title)}) /Producer (FossilSafe) /CreationDate ({now_pdf}) >>".encode("ascii")
        )

        page_ids: List[int] = []
        for ops in self.pages:
            stream = ("\n".join(ops) + "\n").encode("ascii")
            content_id = add_obj(
                f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"endstream"
            )
            page_id = add_obj(
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {self.page_w:.2f} {self.page_h:.2f}] "
                f"/Resources << /Font << /F1 3 0 R /F2 4 0 R /F3 5 0 R >> >> "
                f"/Contents {content_id} 0 R >>".encode("ascii")
            )
            page_ids.append(page_id)

        kids = " ".join(f"{pid} 0 R" for pid in page_ids)
        objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")

        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets: List[int] = [0]
        for idx, body in enumerate(objects, start=1):
            offsets.append(len(out))
            out.extend(f"{idx} 0 obj\n".encode("ascii"))
            out.extend(body)
            out.extend(b"\nendobj\n")

        xref_pos = len(out)
        out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
        out.extend(b"0000000000 65535 f \n")
        for off in offsets[1:]:
            out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
        out.extend(
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 6 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n".encode("ascii")
        )
        return bytes(out)


def _render_tabular_report(
    *,
    title: str,
    subtitle: str,
    metadata: Sequence[Tuple[str, Any]],
    section_title: str,
    columns: Sequence[Tuple[str, float]],
    rows: Sequence[Sequence[Any]],
) -> bytes:
    """Render a paginated US Letter report with summary metadata and file table."""
    builder = _SimplePDFBuilder(page_w=612.0, page_h=792.0)
    margin = 36.0
    usable_w = 612.0 - 2 * margin
    y_top = 756.0
    y_bottom = 48.0
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    def draw_header(ops: List[str], page_num: int, continuation: bool = False) -> float:
        builder.draw_rect(ops, margin, y_top - 34, usable_w, 34, fill_rgb=(0.08, 0.14, 0.22))
        builder.draw_text(
            ops, margin + 10, y_top - 16,
            title + (" (continued)" if continuation else ""),
            font="F2", size=12.5, rgb=(1.0, 1.0, 1.0),
        )
        builder.draw_text(
            ops, margin + 10, y_top - 29,
            subtitle,
            font="F1", size=8.0, rgb=(0.80, 0.86, 0.94),
        )
        builder.draw_text(
            ops, 612.0 - margin - 135, y_top - 22,
            f"Generated {generated[:10]}",
            font="F1", size=7.5, rgb=(0.80, 0.86, 0.94),
        )
        return y_top - 48.0

    def draw_table_header(ops: List[str], y: float) -> float:
        builder.draw_rect(ops, margin, y - 15, usable_w, 15, fill_rgb=(0.90, 0.92, 0.95), stroke_rgb=(0.75, 0.78, 0.82))
        cx = margin + 4
        for label, width in columns:
            builder.draw_text(ops, cx, y - 11, label, font="F2", size=7.5, rgb=(0.12, 0.14, 0.18))
            cx += width
        return y - 17.0

    ops = builder.new_page()
    y = draw_header(ops, 1, continuation=False)

    # Metadata box (2 columns)
    half = usable_w / 2.0
    meta_rows = (len(metadata) + 1) // 2
    box_h = max(24.0, meta_rows * 14.0 + 12.0)
    builder.draw_rect(ops, margin, y - box_h, usable_w, box_h, fill_rgb=(0.97, 0.98, 0.99), stroke_rgb=(0.82, 0.85, 0.89))
    for i, (key, val) in enumerate(metadata):
        col = i % 2
        row = i // 2
        mx = margin + 8 + col * half
        my = y - 13 - row * 14
        val_str = _pdf_safe_text(val)
        if len(val_str) > 36:
            val_str = val_str[:33] + "..."
        builder.draw_text(ops, mx, my, f"{key}:", font="F2", size=8.0, rgb=(0.25, 0.28, 0.34))
        builder.draw_text(ops, mx + 92, my, val_str, font="F1", size=8.0, rgb=(0.08, 0.10, 0.14))
    y -= box_h + 16.0

    builder.draw_text(ops, margin, y, f"{section_title} ({len(rows)} entries)", font="F2", size=10.0, rgb=(0.08, 0.14, 0.22))
    y -= 10.0
    y = draw_table_header(ops, y)

    line_h = 10.0
    for idx, row in enumerate(rows):
        wrapped_cells: List[List[str]] = []
        max_lines = 1
        for (_, width), cell in zip(columns, row):
            chars = max(6, int((width - 8) / 4.2))
            lines = _wrap_text(cell, chars)
            # Keep pathological entries readable without exploding PDF size.
            if len(lines) > 6:
                lines = lines[:5] + [lines[5][:max(1, chars - 3)] + "..."]
            wrapped_cells.append(lines)
            if len(lines) > max_lines:
                max_lines = len(lines)
        row_h = max_lines * line_h + 4.0

        if y - row_h < y_bottom:
            ops = builder.new_page()
            y = draw_header(ops, len(builder.pages), continuation=True)
            y = draw_table_header(ops, y)

        if idx % 2 == 1:
            builder.draw_rect(ops, margin, y - row_h, usable_w, row_h, fill_rgb=(0.97, 0.98, 0.99))

        cx = margin + 4
        for (_, width), lines in zip(columns, wrapped_cells):
            for lidx, line in enumerate(lines):
                builder.draw_text(ops, cx, y - 9 - lidx * line_h, line, font="F3", size=6.8, rgb=(0.12, 0.14, 0.18))
            cx += width
        y -= row_h

    if not rows:
        builder.draw_text(ops, margin + 8, y - 14, "No entries recorded.", font="F1", size=8.5, rgb=(0.45, 0.48, 0.52))

    # Add page footers after total page count is known.
    total_pages = len(builder.pages)
    for pidx, p_ops in enumerate(builder.pages, start=1):
        builder.draw_rect(p_ops, margin, 30, usable_w, 0.5, fill_rgb=(0.78, 0.80, 0.84))
        builder.draw_text(p_ops, margin, 18, "FossilSafe Appliance Report — Offline Verified Output", font="F1", size=7.2, rgb=(0.45, 0.48, 0.52))
        builder.draw_text(p_ops, 612.0 - margin - 62, 18, f"Page {pidx} of {total_pages}", font="F1", size=7.2, rgb=(0.45, 0.48, 0.52))

    return builder.build(title=title)


def generate_job_report_pdf(
    job: Dict[str, Any],
    files: Sequence[Dict[str, Any]],
    verification: Optional[Dict[str, Any]] = None,
) -> bytes:
    """Generate a formatted PDF job completion and file manifest report."""
    job_id = job.get("id", "?")
    tapes = job.get("tapes") or job.get("tape_barcode") or ""
    if isinstance(tapes, list):
        tapes = ", ".join(str(t) for t in tapes)
    total_bytes = sum(int(f.get("file_size") or f.get("size") or 0) for f in files)
    verify_status = (
        verification.get("status")
        if isinstance(verification, dict)
        else (job.get("verification_status") or "not run")
    )
    metadata = [
        ("Job ID", job_id),
        ("Status", job.get("status") or "unknown"),
        ("Name", job.get("name") or f"Job {job_id}"),
        ("Type", job.get("job_type") or job.get("mode") or "backup"),
        ("VOLSER / Tapes", tapes or "none"),
        ("Checksum Alg", job.get("checksum_algorithm") or "sha256"),
        ("Compression", job.get("compression") or "none"),
        ("Encryption", job.get("encryption") or "none"),
        ("Started", job.get("started_at") or job.get("created_at") or "n/a"),
        ("Completed", job.get("completed_at") or "n/a"),
        ("Verification", verify_status),
        ("Total Payload", _format_bytes(total_bytes)),
    ]
    columns = [
        ("Path", 252.0),
        ("Tape", 66.0),
        ("Size", 60.0),
        ("Alg", 52.0),
        ("Checksum (prefix)", 110.0),
    ]
    rows = []
    for f in files:
        alg = str(f.get("checksum_algorithm") or job.get("checksum_algorithm") or "sha256")
        digest = f.get("checksum_sha256") or f.get("checksum") or f.get("sha256") or f.get("checksum_xxhash64") or ""
        rows.append([
            f.get("file_path") or f.get("path") or "",
            f.get("tape_barcode") or "",
            _format_bytes(f.get("file_size") or f.get("size") or 0),
            alg,
            str(digest)[:22],
        ])
    return _render_tabular_report(
        title=f"FossilSafe Job Report #{job_id}",
        subtitle="Backup / Archive Completion & Integrity Manifest",
        metadata=metadata,
        section_title="Archived File Inventory",
        columns=columns,
        rows=rows,
    )


def generate_tape_manifest_pdf(
    tape: Dict[str, Any],
    files: Sequence[Dict[str, Any]],
    catalogs: Optional[Sequence[Dict[str, Any]]] = None,
) -> bytes:
    """Generate a formatted PDF cartridge manifest report."""
    barcode = tape.get("barcode") or "UNKNOWN"
    total_bytes = sum(int(f.get("file_size") or f.get("size") or 0) for f in files)
    metadata = [
        ("VOLSER", barcode),
        ("Status", tape.get("status") or "unknown"),
        ("Alias / Label", tape.get("alias") or "-"),
        ("Media Pool", tape.get("media_pool") or "default"),
        ("Location", tape.get("location") or "library"),
        ("Slot / Drive", tape.get("slot") if tape.get("slot") is not None else "n/a"),
        ("Capacity", _format_bytes(tape.get("capacity_bytes") or 0)),
        ("Used Space", _format_bytes(tape.get("used_bytes") or total_bytes)),
        ("Catalogs", len(catalogs) if catalogs is not None else "n/a"),
        ("Encryption", tape.get("encryption") or "none"),
        ("Last Verified", tape.get("last_verified_at") or "never"),
        ("Total Files", len(files)),
    ]
    columns = [
        ("Path", 268.0),
        ("Job", 40.0),
        ("Size", 60.0),
        ("Alg", 54.0),
        ("Checksum (prefix)", 118.0),
    ]
    rows = []
    for f in files:
        alg = str(f.get("checksum_algorithm") or "sha256")
        digest = f.get("checksum_sha256") or f.get("checksum") or f.get("sha256") or f.get("checksum_xxhash64") or ""
        rows.append([
            f.get("file_path") or f.get("path") or "",
            str(f.get("job_id") or ""),
            _format_bytes(f.get("file_size") or f.get("size") or 0),
            alg,
            str(digest)[:24],
        ])
    return _render_tabular_report(
        title=f"FossilSafe Cartridge Manifest: {barcode}",
        subtitle="LTFS Volume Contents & Audit Reference",
        metadata=metadata,
        section_title="Cartridge File Inventory",
        columns=columns,
        rows=rows,
    )


def generate_verification_report_pdf(
    verification_record: Dict[str, Any],
    details: Optional[Sequence[Dict[str, Any]]] = None,
) -> bytes:
    """Generate a formatted PDF verification / compliance report."""
    report_id = verification_record.get("id", "?")
    metadata = [
        ("Report ID", report_id),
        ("Status", verification_record.get("status") or "unknown"),
        ("Tape VOLSER", verification_record.get("tape_barcode") or verification_record.get("tapes") or "n/a"),
        ("Job ID", verification_record.get("job_id") or "n/a"),
        ("Started", verification_record.get("started_at") or verification_record.get("created_at") or "n/a"),
        ("Completed", verification_record.get("completed_at") or "n/a"),
        ("Verified Files", verification_record.get("files_verified") or verification_record.get("verified_count") or 0),
        ("Failed Files", verification_record.get("files_failed") or verification_record.get("failed_count") or 0),
        ("Missing Files", verification_record.get("files_missing") or verification_record.get("missing_count") or 0),
        ("Unverified", verification_record.get("files_unverified") or verification_record.get("unverified_count") or 0),
        ("Algorithm", verification_record.get("checksum_algorithm") or "sha256"),
        ("Summary", verification_record.get("summary") or verification_record.get("error") or "ok"),
    ]
    columns = [
        ("File Path", 270.0),
        ("Result", 76.0),
        ("Alg", 54.0),
        ("Note / Reason", 140.0),
    ]
    raw_details = details if details is not None else (verification_record.get("details") or [])
    if isinstance(raw_details, dict):
        raw_details = raw_details.get("files") or raw_details.get("results") or []
    rows = []
    for d in raw_details:
        if not isinstance(d, dict):
            continue
        rows.append([
            d.get("file_path") or d.get("path") or "",
            d.get("status") or d.get("result") or "",
            d.get("checksum_algorithm") or verification_record.get("checksum_algorithm") or "sha256",
            d.get("error") or d.get("reason") or "",
        ])
    return _render_tabular_report(
        title=f"FossilSafe Verification Report #{report_id}",
        subtitle="Independent Media Integrity & Compliance Verification",
        metadata=metadata,
        section_title="Verification Findings",
        columns=columns,
        rows=rows,
    )


def generate_barcode_labels_pdf(
    barcodes: Sequence[str],
    *,
    layout: str = "avery_5160",
    color_coded: bool = True,
) -> bytes:
    """Generate a printable Code 39 LTO barcode label sheet PDF (100% print scale)."""
    if layout not in LABEL_LAYOUTS:
        raise ValueError(f"Unsupported layout '{layout}'. Choose from: {', '.join(sorted(LABEL_LAYOUTS))}")
    if not barcodes:
        raise ValueError("At least one barcode is required")
    validated = [validate_lto_barcode(b) for b in barcodes]

    spec = LABEL_LAYOUTS[layout]
    page_w = spec["page_w"]
    page_h = spec["page_h"]
    cols = int(spec["cols"])
    rows = int(spec["rows"])
    per_page = cols * rows
    margin_x = spec["margin_x"]
    margin_top = spec["margin_top"]
    label_w = spec["label_w"]
    label_h = spec["label_h"]
    gap_x = spec["gap_x"]
    gap_y = spec["gap_y"]

    builder = _SimplePDFBuilder(page_w=page_w, page_h=page_h)
    for page_start in range(0, len(validated), per_page):
        ops = builder.new_page()
        batch = validated[page_start:page_start + per_page]
        for slot_idx, code in enumerate(batch):
            r = slot_idx // cols
            c = slot_idx % cols
            lx = margin_x + c * (label_w + gap_x)
            ly = page_h - margin_top - (r + 1) * label_h - r * gap_y

            # Light cut guide border
            builder.draw_rect(ops, lx, ly, label_w, label_h, fill_rgb=(1.0, 1.0, 1.0), stroke_rgb=(0.82, 0.84, 0.86), line_w=0.4)

            # Top human-readable strip with optional standard LTO color-coded character blocks
            pad_x = 8.0
            inner_w = label_w - 2 * pad_x
            strip_h = max(14.0, label_h * 0.25)
            strip_y = ly + label_h - strip_h - 4.0
            cell_w = inner_w / len(code)
            for ci, ch in enumerate(code):
                cx = lx + pad_x + ci * cell_w
                if color_coded and ch in LTO_DIGIT_COLORS:
                    bg = LTO_DIGIT_COLORS[ch]
                    fg = (0.08, 0.08, 0.08) if ch in ("1", "2", "5", "6") else (1.0, 1.0, 1.0)
                elif color_coded and ci >= 6:
                    bg = (0.14, 0.16, 0.20)
                    fg = (1.0, 1.0, 1.0)
                else:
                    bg = (0.94, 0.95, 0.97)
                    fg = (0.08, 0.10, 0.12)
                builder.draw_rect(ops, cx, strip_y, cell_w - 0.6, strip_h, fill_rgb=bg, stroke_rgb=(0.75, 0.77, 0.80), line_w=0.25)
                font_size = min(strip_h * 0.68, cell_w * 0.75)
                tx = cx + max(1.5, (cell_w - font_size * 0.58) / 2.0)
                ty = strip_y + (strip_h - font_size * 0.72) / 2.0
                builder.draw_text(ops, tx, ty, ch, font="F2", size=font_size, rgb=fg)

            # Code 39 vector bars with mandatory quiet zones on left & right.
            elements = encode_code39_bars(code, include_guards=True)
            total_modules = sum(w for _, w in elements)
            quiet_modules = 10  # >=10X quiet zone for reliable scanning
            module_w = inner_w / (total_modules + 2 * quiet_modules)
            bar_y = ly + 5.0
            bar_h = max(18.0, strip_y - bar_y - 4.0)
            bx = lx + pad_x + quiet_modules * module_w
            for is_bar, mw in elements:
                seg_w = mw * module_w
                if is_bar:
                    builder.draw_rect(ops, bx, bar_y, seg_w, bar_h, fill_rgb=(0.0, 0.0, 0.0))
                bx += seg_w

    return builder.build(title="FossilSafe LTO Code-39 Barcode Labels")
