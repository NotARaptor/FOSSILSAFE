# Encryption, Key Management & KMS Guide

Navigation: [Documentation Hub](README.md) · [Security](SECURITY.md) · [Backup & Archival](BACKUP_AND_ARCHIVAL.md) · [Restore & DR](RESTORE_AND_DR.md) · [Compatibility](COMPATIBILITY.md)

---

## 1. Software Zero-Knowledge Encryption (`EncryptionManager`)

Software file encryption is implemented in `backend/utils/encryption.py` (`EncryptionManager`):

- **Cipher & KDF**: Chunked **AES-256-GCM** (`1 MiB` chunks) with **Scrypt** key derivation (`n=2^14`, `r=8`, `p=1`, `16`-byte random salt, `32`-byte derived key).
- **Wire format (`FSLTO02\x00`)**: 8-byte header + 16-byte salt + `[4-byte length][12-byte nonce][ciphertext+tag]` per chunk, binding `(version=2, chunk_index, is_final)` as AAD to prevent chunk reordering or truncation. Backward-compatible decryption is retained for legacy `FOSSILSAFE_v1:` streams.
- **Zero-Knowledge Handling**: Passphrases are supplied per backup or restore request (`encryption: "software"`, `encryption_password`) in memory and are not required in the catalog database.

> **Implementation note:** `backend/encryption.py` contains an unused GPG wrapper (`TapeEncryption`), which is not invoked anywhere in the active backup/restore pipeline.

---

## 2. Stored Credentials & Signing Keys

| Key Material | Default Path | Algorithm | Purpose |
|---|---|---|---|
| **Credential Key** | `/var/lib/fossilsafe/credential_key.bin` (`0600`) | Fernet (AES-128-CBC + HMAC-SHA256) | Encrypts saved source passwords, Vault token, OIDC `client_secret`, and SMTP password in SQLite |
| **Catalog Signing Keypair** | `/var/lib/fossilsafe/keys/appliance.{key,pub}` | Ed25519 | Signs per-tape `FOSSILSAFE_CATALOGS/*.json` and DR `FOSSILSAFE_EXTERNAL_CATALOG.json` |
| **Audit Signing Key** | `/etc/fossilsafe/audit_key.pem` (`FOSSIL_SAFE_AUDIT_KEY_PATH`) | Ed25519 | Signs `audit_log` hash-chain entries (`backend/utils/hashing.py`) |
| **Flask Session Secret** | `/var/lib/fossilsafe/.flask_secret` (`0600`) | HMAC secret | Signs Flask session cookies |

---

## 3. LTO Hardware Encryption & KMS Providers

FossilSafe targets LTO-4+ native drive encryption via `stenc` (`stenc -f <dev> -e -k -`), configured in SQLite `settings` via **Settings > Maintenance** (`GET/POST /api/kms/config`) — **not** `/etc/fossilsafe/config.json`.

### KMS Provider Status

| Provider | DB Setting `kms_type` | Implemented Behavior | Operational Notes |
|---|---|---|---|
| **Local Keystore** | `local` (default) | Fernet-encrypted `.key` files under `${FOSSILSAFE_DATA_DIR:-/var/lib/fossilsafe}/encryption_keys/` with master key rotation (`POST /api/kms/rotate`) and non-active key deletion | Active by default; LTO hardware encryption additionally requires host `stenc` binary and LTO-4+ drive |
| **HashiCorp Vault** | `vault` | KV v2 HTTP client (`/v1/<mount>/data/fossilsafe/tape-keys/<key_id>`, `X-Vault-Token`, `VAULT_ADDR`/`VAULT_TOKEN` fallbacks) | Connectivity checked on save (`POST /api/kms/config`) and live health (`GET /api/kms/status`); master key rotation is local-only (`HTTP 400` on Vault) |
| **AWS KMS / KMIP** | — | Not implemented | Mentioned in older module docstrings only; no runtime provider exists |

---

## 4. Key Backup, Rotation & Key-Loss Implications

- **Zero-Knowledge Software Passphrase Loss**: Passphrases are **not** escrowed or recoverable. Losing the passphrase for a software-encrypted tape makes its encrypted files **permanently unrecoverable**.
- **Hardware Tape Key Loss**: Losing the KMS key/passphrase protecting an LTO hardware-encrypted cartridge makes the cartridge permanently unreadable.
- **Appliance Secret Backup**: Back up `/var/lib/fossilsafe/credential_key.bin`, `/var/lib/fossilsafe/keys/appliance.*`, `/etc/fossilsafe/audit_key.pem`, `/var/lib/fossilsafe/compliance_hmac.key` (if present), and `/etc/fossilsafe/config.json` securely offline so DR restores can decrypt saved credentials and verify historical tape signatures.
- **Key Rotation**:
  - Source credential key rotation: `/usr/local/bin/fossilsafe-rotate-key` (host CLI).
  - Local KMS master key rotation: `POST /api/kms/rotate` or `fsafe-cli kms rotate --yes` (supported for `local` provider).
