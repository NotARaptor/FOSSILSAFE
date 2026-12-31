"""Source version and the exact installed appliance build identifier."""
import json
from pathlib import Path

__version__ = "1.1.1"
__release_date__ = "2026-12-31"


def appliance_version():
    manifest = Path(__file__).resolve().parents[1] / "RELEASE_MANIFEST.json"
    try:
        version = json.loads(manifest.read_text(encoding="utf-8"))["version"]
    except FileNotFoundError:
        return __version__
    except (OSError, ValueError, TypeError, KeyError):
        return "unknown"
    return version if isinstance(version, str) and version else "unknown"
