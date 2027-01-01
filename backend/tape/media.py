"""Native capacity and planning rate for supported LTO cartridge formats."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class LtoMediaSpec:
    generation: str
    capacity_bytes: int
    write_bytes_per_second: int
    compression_ratio: float = 2.5


LTO_GENERATION_SPECS = {
    "LTO-5": LtoMediaSpec("LTO-5", 1_500_000_000_000, 140_000_000, 2),
    "LTO-6": LtoMediaSpec("LTO-6", 2_500_000_000_000, 160_000_000),
    "LTO-7": LtoMediaSpec("LTO-7", 6_000_000_000_000, 300_000_000),
    "LTO-8": LtoMediaSpec("LTO-8", 12_000_000_000_000, 360_000_000),
    "LTO-9": LtoMediaSpec("LTO-9", 18_000_000_000_000, 400_000_000),
}

LTO_MEDIA_SPECS = {
    "L5": LTO_GENERATION_SPECS["LTO-5"],
    "L6": LTO_GENERATION_SPECS["LTO-6"],
    "L7": LTO_GENERATION_SPECS["LTO-7"],
    "L8": LTO_GENERATION_SPECS["LTO-8"],
    "L9": LTO_GENERATION_SPECS["LTO-9"],
    # Type M is an LTO-7 cartridge initialized by an LTO-8 drive.
    "M8": LtoMediaSpec("LTO-8", 9_000_000_000_000, 300_000_000),
}

FALLBACK_MEDIA_SPEC = LTO_GENERATION_SPECS["LTO-6"]


def get_lto_media_spec(barcode: str | None, generation: str | None = None) -> LtoMediaSpec | None:
    """Resolve the specific cartridge format first, then the reported generation."""
    suffix = (barcode or "").strip()[-2:].upper()
    return LTO_MEDIA_SPECS.get(suffix) or LTO_GENERATION_SPECS.get(generation or "")


def infer_lto_generation(barcode: str | None) -> tuple[str, int]:
    """Return the inferred generation and native capacity for inventory."""
    spec = get_lto_media_spec(barcode)
    if spec:
        return spec.generation, spec.capacity_bytes
    return "Unknown", FALLBACK_MEDIA_SPEC.capacity_bytes


def detect_lto_drive_generation(model: str | None) -> str:
    """Extract a generation from LTO and Ultrium drive model names."""
    match = re.search(
        r"\b(?:LTO(?:[ -]+ULTRIUM)?|ULTRIUM|ULT[ -]*3580)[ -]*(?:HH|TD)?[ -]*(\d+)\b",
        model or "",
        re.IGNORECASE,
    )
    if match:
        generation = f"LTO-{int(match[1])}"
        if generation in LTO_GENERATION_SPECS:
            return generation
    return "LTO"
