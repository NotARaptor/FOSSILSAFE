import os
import struct
import hashlib
import json
import base64
from typing import Tuple, Optional, BinaryIO
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

# Constants
SALT_SIZE = 16
NONCE_SIZE = 12
TAG_SIZE = 16
CHUNK_SIZE = 1024 * 1024  # 1MB chunks for better throughput
MAX_CHUNK_SIZE = CHUNK_SIZE + 1024  # Sanity limit for decryption (DoS protection)
HEADER_v1 = b'FOSSILSAFE_v1:'
HEADER_v2 = b'FSLTO02\x00'
HEADER_v3 = b'FSLTO03\x00'
COMP_ALGO_IDS = {'none': 0, 'gzip': 1, 'zstd': 2, 'lz4': 3}
COMP_ALGO_NAMES = {v: k for k, v in COMP_ALGO_IDS.items()}
FLAG_FINAL_CHUNK = 0x01
MAX_V3_CHUNK_SIZE = 16 * 1024 * 1024 + 4096


def is_encrypted_header(raw: bytes) -> bool:
    """Return True if raw header bytes match any supported FossilSafe encryption header."""
    if not raw:
        return False
    return raw.startswith(HEADER_v3) or raw.startswith(HEADER_v2) or raw.startswith(HEADER_v1)

class EncryptionManager:
    """
    Handles zero-knowledge encryption using AES-256-GCM.
    
    Format:
    [Header][Salt (16)][Nonce (12)][Ciphertext_Chunk_1][Tag_1][Nonce_2]...
    
    Streaming GCM strategy:
    To support large files without loading them entirely into memory, we must
    encrypt/decrypt in chunks. Each chunk is effectively a separate GCM message 
    with its own distinct nonce (incremented or random).
    
    Structure v1:
    - Header: 'FOSSILSAFE_v1:' (UTF-8 bytes)
    - Master Salt: 16 bytes (used to derive Key from Passphrase)
    - For each chunk:
        - Nonce: 12 bytes
        - Ciphertext: N bytes
        - Tag: 16 bytes
    """
    
    def __init__(self, key: bytes, salt: bytes = None):
        """
        Initialize with a raw 32-byte key (AES-256).
        Optionally pass salt to be written to headers.
        """
        if len(key) != 32:
            raise ValueError("Key must be exactly 32 bytes for AES-256")
        self.key = key
        self.salt = salt
        self.aesgcm = AESGCM(key)

    @staticmethod
    def derive_key(passphrase: str, salt: Optional[bytes] = None) -> Tuple[bytes, bytes]:
        """
        Derive a 32-byte key from a passphrase using Scrypt.
        Returns (key, salt).
        """
        if salt is None:
            salt = os.urandom(SALT_SIZE)
            
        kdf = Scrypt(
            salt=salt,
            length=32,
            n=2**14,
            r=8,
            p=1,
        )
        key = kdf.derive(passphrase.encode('utf-8'))
        return key, salt

    def encrypt_file(self, input_path: str, output_path: str) -> None:
        """Encrypts a file and writes to output_path."""
        with open(input_path, 'rb') as fin, open(output_path, 'wb') as fout:
            self.encrypt_stream(fin, fout)

    def decrypt_file(self, input_path: str, output_path: str) -> None:
        """Decrypts a file and writes to output_path."""
        with open(input_path, 'rb') as fin, open(output_path, 'wb') as fout:
            self.decrypt_stream(fin, fout)

    def encrypt_stream(self, reader: BinaryIO, writer: BinaryIO, salt: bytes = None) -> None:
        """Encrypts data from reader and writes to writer."""
        return self._encrypt_stream_with_len(reader, writer, salt if salt else self.salt)

    def decrypt_stream(self, reader: BinaryIO, writer: BinaryIO) -> None:
        """Decrypts data from reader and writes to writer."""
        return self._decrypt_stream_with_len(reader, writer)

    def encrypt_stream_v3(
        self,
        reader: BinaryIO,
        writer: BinaryIO,
        salt: bytes = None,
        comp_algo: str = 'none',
        chunk_size: int = 4 * 1024 * 1024,
    ) -> None:
        """Streaming authenticated chunk format v3 with final-chunk flag and full AAD binding.

        Layout:
          [HEADER_v3(8)][Salt(16)][CompAlgo(1)]
          Repeated per chunk:
            [ChunkIndex(8)][Flags(1)][ChunkLen(4)][Nonce(12)][Ciphertext+Tag]
        """
        if salt is None:
            salt = self.salt if self.salt is not None else b'\x00' * SALT_SIZE
        if len(salt) != SALT_SIZE:
            raise ValueError(f"Salt must be {SALT_SIZE} bytes")
        algo_id = COMP_ALGO_IDS.get((comp_algo or 'none').lower(), 0)
        writer.write(HEADER_v3)
        writer.write(salt)
        writer.write(struct.pack('>B', algo_id))

        chunk_index = 0
        current = reader.read(chunk_size)
        while True:
            nxt = reader.read(chunk_size) if current else b''
            flags = 0 if nxt else FLAG_FINAL_CHUNK
            aad = HEADER_v3 + salt + struct.pack('>BQB', algo_id, chunk_index, flags)
            nonce = os.urandom(NONCE_SIZE)
            ciphertext = self.aesgcm.encrypt(nonce, current, aad)
            writer.write(struct.pack('>QBI', chunk_index, flags, len(ciphertext)))
            writer.write(nonce)
            writer.write(ciphertext)
            if flags & FLAG_FINAL_CHUNK:
                break
            current = nxt
            chunk_index += 1

    def decrypt_stream_v3(self, reader: BinaryIO, writer: BinaryIO) -> Tuple[bytes, str]:
        """Decrypt a v3 streaming authenticated payload, rejecting truncation or reordering."""
        hdr = reader.read(len(HEADER_v3))
        if hdr != HEADER_v3:
            raise ValueError(f"Invalid v3 header: expected {HEADER_v3!r}, got {hdr!r}")
        salt = reader.read(SALT_SIZE)
        if len(salt) < SALT_SIZE:
            raise ValueError("Truncated v3 stream (salt)")
        algo_raw = reader.read(1)
        if len(algo_raw) < 1:
            raise ValueError("Truncated v3 stream (comp_algo)")
        algo_id = struct.unpack('>B', algo_raw)[0]
        comp_algo = COMP_ALGO_NAMES.get(algo_id, 'none')

        expected_index = 0
        saw_final = False
        while True:
            meta = reader.read(13)
            if not meta:
                if not saw_final:
                    raise ValueError("Truncated v3 encrypted stream: missing final chunk flag")
                break
            if len(meta) < 13:
                raise ValueError("Truncated v3 stream (chunk header)")
            chunk_index, flags, length = struct.unpack('>QBI', meta)
            if chunk_index != expected_index:
                raise ValueError(f"Chunk reordering detected: expected {expected_index}, got {chunk_index}")
            if length > MAX_V3_CHUNK_SIZE:
                raise ValueError(f"v3 chunk size {length} exceeds maximum {MAX_V3_CHUNK_SIZE}")
            nonce = reader.read(NONCE_SIZE)
            if len(nonce) < NONCE_SIZE:
                raise ValueError("Truncated v3 stream (nonce)")
            ciphertext = reader.read(length)
            if len(ciphertext) < length:
                raise ValueError("Truncated v3 stream (ciphertext)")

            aad = HEADER_v3 + salt + struct.pack('>BQB', algo_id, chunk_index, flags)
            plaintext = self.aesgcm.decrypt(nonce, ciphertext, aad)
            writer.write(plaintext)
            expected_index += 1
            if flags & FLAG_FINAL_CHUNK:
                saw_final = True
                if reader.read(1):
                    raise ValueError("Trailing bytes after v3 final chunk")
                break
        if not saw_final:
            raise ValueError("Truncated v3 encrypted stream: missing final chunk")
        return salt, comp_algo
            
    def _encrypt_stream_with_len(self, reader: BinaryIO, writer: BinaryIO, salt: bytes = None) -> None:
        """
        Robust stream encryption with length framing, embedded salt, and AAD chunk binding.
        Structure v2: [HEADER_v2(8)][Salt(16)][ChunkLength(4)][Nonce(12)][Ciphertext]...
        """
        writer.write(HEADER_v2)

        if salt is None:
            salt = b'\x00' * SALT_SIZE

        if len(salt) != SALT_SIZE:
            raise ValueError(f"Salt must be {SALT_SIZE} bytes")

        writer.write(salt)

        chunk_index = 0
        current = reader.read(CHUNK_SIZE)
        while True:
            nxt = reader.read(CHUNK_SIZE) if current else b''
            is_final = 0 if nxt else 1
            aad = struct.pack('>BQI', 2, chunk_index, is_final)
            nonce = os.urandom(NONCE_SIZE)
            ciphertext = self.aesgcm.encrypt(nonce, current, aad)

            length = len(ciphertext)
            writer.write(length.to_bytes(4, byteorder='big'))
            writer.write(nonce)
            writer.write(ciphertext)
            if is_final:
                break
            current = nxt
            chunk_index += 1

    def _decrypt_stream_with_len(self, reader: BinaryIO, writer: BinaryIO) -> Optional[bytes]:
        """
        Robust stream decryption supporting v2 (AAD-bound) and legacy v1 headers.
        Returns the salt read from header.
        """
        first = reader.read(len(HEADER_v2))
        if not first:
            return None
        if first == HEADER_v2:
            version = 2
        else:
            rest = reader.read(len(HEADER_v1) - len(HEADER_v2))
            if first + rest != HEADER_v1:
                raise ValueError(f"Invalid header. Expected {HEADER_v2} or {HEADER_v1}, got {(first + rest)[:20]}")
            version = 1

        file_salt = reader.read(SALT_SIZE)
        if len(file_salt) < SALT_SIZE:
            raise ValueError("Truncated stream (salt)")

        if version == 2:
            len_bytes = reader.read(4)
            if not len_bytes:
                raise ValueError("Truncated encrypted stream: missing final chunk")
            chunk_index = 0
            while True:
                if len(len_bytes) < 4:
                    raise ValueError("Truncated stream (length)")
                length = int.from_bytes(len_bytes, byteorder='big')
                if length > MAX_CHUNK_SIZE:
                    raise ValueError(f"Chunk size {length} exceeds maximum allowed {MAX_CHUNK_SIZE}. Possible corrupted file or attack.")
                nonce = reader.read(NONCE_SIZE)
                if len(nonce) < NONCE_SIZE:
                    raise ValueError("Truncated stream (nonce)")
                ciphertext = reader.read(length)
                if len(ciphertext) < length:
                    raise ValueError("Truncated stream (ciphertext)")

                next_len_bytes = reader.read(4)
                if 0 < len(next_len_bytes) < 4:
                    raise ValueError("Truncated stream (trailing length)")
                is_final = 1 if not next_len_bytes else 0
                aad = struct.pack('>BQI', 2, chunk_index, is_final)
                plaintext = self.aesgcm.decrypt(nonce, ciphertext, aad)
                writer.write(plaintext)
                if is_final:
                    break
                len_bytes = next_len_bytes
                chunk_index += 1
            return file_salt

        while True:
            len_bytes = reader.read(4)
            if not len_bytes:
                break
            if len(len_bytes) < 4:
                raise ValueError("Truncated stream (length)")

            length = int.from_bytes(len_bytes, byteorder='big')
            if length > MAX_CHUNK_SIZE:
                raise ValueError(f"Chunk size {length} exceeds maximum allowed {MAX_CHUNK_SIZE}. Possible corrupted file or attack.")

            nonce = reader.read(NONCE_SIZE)
            if len(nonce) < NONCE_SIZE:
                raise ValueError("Truncated stream (nonce)")

            ciphertext = reader.read(length)
            if len(ciphertext) < length:
                raise ValueError("Truncated stream (ciphertext)")

            plaintext = self.aesgcm.decrypt(nonce, ciphertext, None)
            writer.write(plaintext)

        return file_salt

    @staticmethod
    def read_salt(input_path: str) -> bytes:
        """Extract salt from encrypted file header (v1, v2, or v3)."""
        with open(input_path, 'rb') as f:
            first = f.read(len(HEADER_v2))
            if first not in (HEADER_v2, HEADER_v3):
                rest = f.read(len(HEADER_v1) - len(HEADER_v2))
                if first + rest != HEADER_v1:
                    raise ValueError(f"Invalid header. Expected {HEADER_v3}, {HEADER_v2}, or {HEADER_v1}")
            salt = f.read(SALT_SIZE)
            if len(salt) < SALT_SIZE:
                raise ValueError("File too short")
            return salt


_SECRET_PREFIX = "enc:v1:"


def _get_setting_fernet():
    from pathlib import Path
    from cryptography.fernet import Fernet
    from backend.config_store import get_credential_key_path

    key_path = Path(get_credential_key_path())
    if key_path.exists():
        return Fernet(key_path.read_bytes())
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key()
    fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(key)
    return Fernet(key)


def encrypt_secret(plaintext: Optional[str]) -> str:
    """Encrypt a secret setting value with the appliance credential key."""
    if not plaintext:
        return ""
    if str(plaintext).startswith(_SECRET_PREFIX):
        return str(plaintext)
    token = _get_setting_fernet().encrypt(str(plaintext).encode("utf-8")).decode("ascii")
    return f"{_SECRET_PREFIX}{token}"


def decrypt_secret(value: Optional[str]) -> str:
    """Decrypt a secret setting value, preserving legacy plaintext values."""
    if not value:
        return ""
    text = str(value)
    if not text.startswith(_SECRET_PREFIX):
        return text
    raw = text[len(_SECRET_PREFIX):].encode("ascii")
    return _get_setting_fernet().decrypt(raw).decode("utf-8")
