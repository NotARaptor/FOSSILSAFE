"""Scoped, expirable, revocable API key storage backed by SQLite."""
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
from typing import Dict, List, Optional, Tuple

VALID_API_KEY_ROLES = ("admin", "operator", "viewer")
API_KEY_PREFIX = "fsk_"
_LAST_USED_DEBOUNCE_SECONDS = 60


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        parsed = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except (TypeError, ValueError):
        return None


def _hash_key(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def _public_record(row: Dict) -> Dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "key_prefix": row["key_prefix"],
        "role": row["role"],
        "created_by": row.get("created_by"),
        "created_at": row["created_at"],
        "expires_at": row.get("expires_at"),
        "revoked_at": row.get("revoked_at"),
        "last_used_at": row.get("last_used_at"),
    }


class ApiKeyStore:
    """Manages scoped API keys stored as SHA-256 hashes in SQLite."""

    def __init__(self, db):
        self.db = db
        self._ensure_table()

    def _ensure_table(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS api_keys (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                key_prefix TEXT NOT NULL UNIQUE,
                key_hash TEXT NOT NULL,
                role TEXT NOT NULL,
                created_by INTEGER,
                created_at TEXT NOT NULL,
                expires_at TEXT,
                revoked_at TEXT,
                last_used_at TEXT
            )
            """
        )
        self.db.commit()

    def create(
        self,
        name: str,
        role: str,
        expires_in_days: Optional[int] = None,
        created_by: Optional[int] = None,
    ) -> Tuple[Dict, str]:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("API key name is required")
        if len(clean_name) > 64:
            raise ValueError("API key name must be at most 64 characters")

        clean_role = (role or "").strip().lower()
        if clean_role not in VALID_API_KEY_ROLES:
            raise ValueError(f"Role must be one of: {', '.join(VALID_API_KEY_ROLES)}")

        now = _now_utc()
        expires_at = None
        if expires_in_days is not None:
            if isinstance(expires_in_days, bool) or not isinstance(expires_in_days, int):
                raise ValueError("expires_in_days must be an integer between 1 and 3650")
            if expires_in_days < 1 or expires_in_days > 3650:
                raise ValueError("expires_in_days must be between 1 and 3650")
            expires_at = _iso_utc(now + timedelta(days=expires_in_days))

        prefix = secrets.token_hex(4)
        secret_part = secrets.token_urlsafe(32)
        plaintext = f"{API_KEY_PREFIX}{prefix}_{secret_part}"
        key_hash = _hash_key(plaintext)
        created_at = _iso_utc(now)

        cursor = self.db.execute(
            """
            INSERT INTO api_keys (name, key_prefix, key_hash, role, created_by, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (clean_name, prefix, key_hash, clean_role, created_by, created_at, expires_at),
        )
        self.db.commit()
        record = {
            "id": cursor.lastrowid,
            "name": clean_name,
            "key_prefix": prefix,
            "role": clean_role,
            "created_by": created_by,
            "created_at": created_at,
            "expires_at": expires_at,
            "revoked_at": None,
            "last_used_at": None,
        }
        return record, plaintext

    def list(self) -> List[Dict]:
        rows = self.db.execute(
            """
            SELECT id, name, key_prefix, role, created_by, created_at, expires_at, revoked_at, last_used_at
            FROM api_keys
            ORDER BY id DESC
            """
        ).fetchall()
        return [_public_record(dict(row)) for row in rows]

    def get(self, key_id: int) -> Optional[Dict]:
        row = self.db.execute(
            """
            SELECT id, name, key_prefix, role, created_by, created_at, expires_at, revoked_at, last_used_at
            FROM api_keys
            WHERE id = ?
            """,
            (key_id,),
        ).fetchone()
        return _public_record(dict(row)) if row else None

    def revoke(self, key_id: int) -> bool:
        now_iso = _iso_utc(_now_utc())
        cursor = self.db.execute(
            "UPDATE api_keys SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
            (now_iso, key_id),
        )
        self.db.commit()
        return cursor.rowcount > 0

    def verify(self, plaintext: str) -> Optional[Dict]:
        if not isinstance(plaintext, str) or not plaintext.startswith(API_KEY_PREFIX):
            return None
        remainder = plaintext[len(API_KEY_PREFIX):]
        sep = remainder.find("_")
        if sep != 8:
            return None
        prefix = remainder[:sep]
        if not all(c in "0123456789abcdef" for c in prefix):
            return None

        row = self.db.execute(
            """
            SELECT id, name, key_prefix, key_hash, role, created_by, created_at, expires_at, revoked_at, last_used_at
            FROM api_keys
            WHERE key_prefix = ?
            """,
            (prefix,),
        ).fetchone()
        if not row:
            return None

        data = dict(row)
        expected_hash = data.get("key_hash") or ""
        if not hmac.compare_digest(_hash_key(plaintext), expected_hash):
            return None

        if data.get("revoked_at"):
            return None

        now = _now_utc()
        expires_at = _parse_iso(data.get("expires_at"))
        if expires_at is not None and now >= expires_at:
            return None

        last_used = _parse_iso(data.get("last_used_at"))
        if last_used is None or (now - last_used).total_seconds() >= _LAST_USED_DEBOUNCE_SECONDS:
            now_iso = _iso_utc(now)
            try:
                self.db.execute(
                    "UPDATE api_keys SET last_used_at = ? WHERE id = ?",
                    (now_iso, data["id"]),
                )
                self.db.commit()
                data["last_used_at"] = now_iso
            except Exception:
                pass

        return _public_record(data)
