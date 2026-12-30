"""Encrypted Mission Data Load (MDL) cryptographic packer & fail-closed verifier.

Requirement: MOB-OPS-001
- Inner AEAD encryption: AES-256-GCM (`cryptography.hazmat.primitives.ciphers.aead.AESGCM`)
  with canonical JSON header bound as Associated Authenticated Data (AAD).
- Outer integrity envelope: HMAC-SHA256 (Encrypt-then-MAC) computed over
  canonical header + nonce + ciphertext using an HKDF-separated MAC subkey.
- Key inputs: raw 32-byte key (or 64-char hex) OR passphrase stretched via
  PBKDF2-HMAC-SHA256 (200,000 iterations, random 16-byte salt).
- Fail-closed checks: wrong key, tampered header/nonce/ciphertext/HMAC,
  header-vs-body metadata mismatch, expired/not-yet-valid UTC mission window,
  and missing required mission manifest fields.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

MDL_FORMAT = "OCUDU-MDL-v1"
MDL_VERSION = 1
PBKDF2_ITERATIONS = 200_000
AES_KEY_LEN = 32
NONCE_LEN = 12
SALT_LEN = 16

REQUIRED_MANIFEST_SECTIONS = (
    "mission_id",
    "valid_from",
    "expires_at",
    "node",
    "rf",
    "security",
    "pace_plan",
    "subscribers",
)

logger = logging.getLogger("ocudu.mobile.mdl_crypto")


class MDLError(Exception):
    """Base exception for all Mission Data Load failures."""


class MDLAuthError(MDLError):
    """Raised when the mission key is invalid or authentication fails."""


class MDLIntegrityError(MDLError):
    """Raised when the outer HMAC-SHA256 or GCM AAD/tag detects tampering."""


class MDLExpiredError(MDLError):
    """Raised when the current UTC time is past the mission expires_at window."""


class MDLNotYetValidError(MDLError):
    """Raised when the current UTC time is before the mission valid_from window."""


class MDLSchemaError(MDLError):
    """Raised when the mission manifest or MDL envelope fails schema validation."""


@dataclass(frozen=True)
class MDLHeader:
    """Unencrypted, authenticated metadata header for an .mdl bundle."""

    format: str
    version: int
    mission_id: str
    node_id: str
    node_role: str
    kdf: str
    salt_b64: str
    nonce_b64: str
    valid_from: str
    expires_at: str
    created_at: str
    payload_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "version": self.version,
            "mission_id": self.mission_id,
            "node_id": self.node_id,
            "node_role": self.node_role,
            "kdf": self.kdf,
            "salt_b64": self.salt_b64,
            "nonce_b64": self.nonce_b64,
            "valid_from": self.valid_from,
            "expires_at": self.expires_at,
            "created_at": self.created_at,
            "payload_sha256": self.payload_sha256,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MDLHeader":
        required = (
            "format",
            "version",
            "mission_id",
            "node_id",
            "node_role",
            "kdf",
            "salt_b64",
            "nonce_b64",
            "valid_from",
            "expires_at",
            "created_at",
            "payload_sha256",
        )
        missing = [field for field in required if field not in data]
        if missing:
            raise MDLSchemaError(f"MDL header missing fields: {', '.join(missing)}")
        if data["format"] != MDL_FORMAT or data["version"] != MDL_VERSION:
            raise MDLSchemaError(
                f"Unsupported MDL format/version: {data['format']!r} v{data['version']!r}"
            )
        return cls(
            format=str(data["format"]),
            version=int(data["version"]),
            mission_id=str(data["mission_id"]),
            node_id=str(data["node_id"]),
            node_role=str(data["node_role"]),
            kdf=str(data["kdf"]),
            salt_b64=str(data["salt_b64"]),
            nonce_b64=str(data["nonce_b64"]),
            valid_from=str(data["valid_from"]),
            expires_at=str(data["expires_at"]),
            created_at=str(data["created_at"]),
            payload_sha256=str(data["payload_sha256"]),
        )


@dataclass(frozen=True)
class UnpackedMDL:
    """Verified and decrypted Mission Data Load result."""

    header: MDLHeader
    manifest: dict[str, Any]
    verified_at_utc: str


def _json_log(event: str, **fields: Any) -> None:
    record = {
        "event": event,
        "ts_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        **fields,
    }
    logger.info(json.dumps(record, sort_keys=True))


def _canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def parse_utc_timestamp(ts: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp strictly requiring timezone awareness."""
    if not isinstance(ts, str) or not ts.strip():
        raise MDLSchemaError("Timestamp must be a non-empty ISO-8601 UTC string")
    raw = ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise MDLSchemaError(f"Invalid ISO-8601 timestamp {ts!r}: {exc}") from exc
    if dt.tzinfo is None:
        raise MDLSchemaError(f"Timestamp must include UTC/timezone offset: {ts!r}")
    return dt.astimezone(timezone.utc)


def validate_manifest_schema(manifest: dict[str, Any]) -> None:
    """Validate that a mission manifest contains all mandatory operational sections."""
    if not isinstance(manifest, dict):
        raise MDLSchemaError("Mission manifest root must be a mapping")
    missing = [key for key in REQUIRED_MANIFEST_SECTIONS if key not in manifest]
    if missing:
        raise MDLSchemaError(f"Mission manifest missing required sections: {', '.join(missing)}")

    valid_from = parse_utc_timestamp(str(manifest["valid_from"]))
    expires_at = parse_utc_timestamp(str(manifest["expires_at"]))
    if expires_at <= valid_from:
        raise MDLSchemaError(
            f"Mission expires_at ({manifest['expires_at']}) must be after valid_from ({manifest['valid_from']})"
        )

    node = manifest["node"]
    if not isinstance(node, dict) or not node.get("node_id") or not node.get("role"):
        raise MDLSchemaError("manifest.node must define non-empty 'node_id' and 'role'")

    rf = manifest["rf"]
    if not isinstance(rf, dict) or "band" not in rf or "dl_arfcn" not in rf:
        raise MDLSchemaError("manifest.rf must define 'band' and 'dl_arfcn'")

    sec = manifest["security"]
    if not isinstance(sec, dict) or not isinstance(sec.get("oam_hmac_secrets"), dict):
        raise MDLSchemaError("manifest.security must define 'oam_hmac_secrets' mapping")
    if not sec["oam_hmac_secrets"]:
        raise MDLSchemaError("manifest.security.oam_hmac_secrets must not be empty (fail-closed)")

    subs = manifest["subscribers"]
    if not isinstance(subs, list) or len(subs) == 0:
        raise MDLSchemaError("manifest.subscribers must be a non-empty list")


def generate_mission_key() -> bytes:
    """Generate a cryptographically secure 256-bit AES mission key."""
    return os.urandom(AES_KEY_LEN)


def parse_hex_key(key_hex: str) -> bytes:
    """Parse and validate a 64-character hex string into a 32-byte AES-256 key."""
    cleaned = key_hex.strip()
    try:
        key = bytes.fromhex(cleaned)
    except ValueError as exc:
        raise MDLAuthError("Mission key must be valid hexadecimal") from exc
    if len(key) != AES_KEY_LEN:
        raise MDLAuthError(
            f"Mission key must be exactly {AES_KEY_LEN} bytes (64 hex chars), got {len(key)} bytes"
        )
    return key


def _derive_master_key(
    *,
    key: bytes | None,
    passphrase: str | None,
    salt: bytes,
    kdf: str,
) -> bytes:
    if key is not None and passphrase is not None:
        raise ValueError("Specify either 'key' or 'passphrase', not both")
    if key is None and passphrase is None:
        raise MDLAuthError("A 256-bit key or passphrase is required")

    if kdf == "hkdf-sha256-raw":
        if key is None:
            raise MDLAuthError("Bundle requires raw 256-bit mission key, not passphrase")
        if len(key) != AES_KEY_LEN:
            raise MDLAuthError(f"Raw key must be {AES_KEY_LEN} bytes, got {len(key)}")
        return key

    if kdf == "pbkdf2-hmac-sha256":
        if passphrase is None or not passphrase:
            raise MDLAuthError("Bundle requires non-empty mission passphrase")
        kdf_impl = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=AES_KEY_LEN,
            salt=salt,
            iterations=PBKDF2_ITERATIONS,
        )
        return kdf_impl.derive(passphrase.encode("utf-8"))

    raise MDLSchemaError(f"Unsupported MDL KDF algorithm: {kdf!r}")


def _derive_subkeys(master_key: bytes, salt: bytes) -> tuple[bytes, bytes]:
    """Derive independent AES-256-GCM encryption and HMAC-SHA256 MAC subkeys."""
    hkdf_enc = HKDF(
        algorithm=hashes.SHA256(),
        length=AES_KEY_LEN,
        salt=salt,
        info=b"ocudu-mdl-v1-aes256gcm-enc",
    )
    hkdf_mac = HKDF(
        algorithm=hashes.SHA256(),
        length=AES_KEY_LEN,
        salt=salt,
        info=b"ocudu-mdl-v1-hmac-sha256-outer",
    )
    return hkdf_enc.derive(master_key), hkdf_mac.derive(master_key)


def _compute_outer_hmac(
    mac_key: bytes, header_bytes: bytes, nonce: bytes, ciphertext: bytes
) -> str:
    mac = hmac.new(mac_key, digestmod=hashlib.sha256)
    mac.update(header_bytes)
    mac.update(b".")
    mac.update(nonce)
    mac.update(b".")
    mac.update(ciphertext)
    return mac.hexdigest()


def pack_mdl(
    manifest: dict[str, Any],
    *,
    key: bytes | None = None,
    passphrase: str | None = None,
    now_utc: datetime | None = None,
) -> bytes:
    """Encrypt and authenticate a mission manifest into an .mdl bundle (UTF-8 JSON bytes)."""
    validate_manifest_schema(manifest)
    salt = os.urandom(SALT_LEN)
    nonce = os.urandom(NONCE_LEN)
    kdf = "hkdf-sha256-raw" if key is not None else "pbkdf2-hmac-sha256"

    master_key = _derive_master_key(key=key, passphrase=passphrase, salt=salt, kdf=kdf)
    enc_key, mac_key = _derive_subkeys(master_key, salt)

    plaintext = _canonical_json_bytes(manifest)
    payload_sha256 = hashlib.sha256(plaintext).hexdigest()
    created_dt = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)

    header = MDLHeader(
        format=MDL_FORMAT,
        version=MDL_VERSION,
        mission_id=str(manifest["mission_id"]),
        node_id=str(manifest["node"]["node_id"]),
        node_role=str(manifest["node"]["role"]),
        kdf=kdf,
        salt_b64=base64.b64encode(salt).decode("ascii"),
        nonce_b64=base64.b64encode(nonce).decode("ascii"),
        valid_from=str(manifest["valid_from"]),
        expires_at=str(manifest["expires_at"]),
        created_at=created_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        payload_sha256=payload_sha256,
    )
    header_dict = header.to_dict()
    header_bytes = _canonical_json_bytes(header_dict)

    aesgcm = AESGCM(enc_key)
    ciphertext = aesgcm.encrypt(nonce, plaintext, header_bytes)
    outer_hmac_hex = _compute_outer_hmac(mac_key, header_bytes, nonce, ciphertext)

    envelope = {
        "header": header_dict,
        "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
        "outer_hmac_hex": outer_hmac_hex,
    }
    _json_log(
        "mdl_packed",
        mission_id=header.mission_id,
        node_id=header.node_id,
        kdf=header.kdf,
        payload_bytes=len(plaintext),
    )
    return (json.dumps(envelope, indent=2, sort_keys=True) + "\n").encode("utf-8")


def inspect_mdl_header(bundle_bytes: bytes) -> MDLHeader:
    """Parse and return the unencrypted header metadata without decrypting payload."""
    try:
        envelope = json.loads(bundle_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MDLSchemaError(f"Malformed MDL bundle JSON: {exc}") from exc
    if not isinstance(envelope, dict) or "header" not in envelope:
        raise MDLSchemaError("MDL bundle missing 'header' object")
    if not isinstance(envelope["header"], dict):
        raise MDLSchemaError("MDL 'header' must be a JSON object")
    return MDLHeader.from_dict(envelope["header"])


def unpack_mdl(
    bundle_bytes: bytes,
    *,
    key: bytes | None = None,
    passphrase: str | None = None,
    now_utc: datetime | None = None,
) -> UnpackedMDL:
    """Verify outer HMAC-SHA256, decrypt AES-256-GCM payload, and enforce mission validity window.

    Fails closed on wrong key, tampered header/ciphertext/HMAC, schema error,
    or expired / not-yet-valid UTC mission window.
    """
    try:
        envelope = json.loads(bundle_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MDLSchemaError(f"Malformed MDL bundle JSON: {exc}") from exc

    if not isinstance(envelope, dict):
        raise MDLSchemaError("MDL envelope must be a JSON object")
    for required_key in ("header", "ciphertext_b64", "outer_hmac_hex"):
        if required_key not in envelope:
            raise MDLSchemaError(f"MDL envelope missing required field: {required_key}")

    header = MDLHeader.from_dict(envelope["header"])
    header_bytes = _canonical_json_bytes(envelope["header"])

    try:
        salt = base64.b64decode(header.salt_b64, validate=True)
        nonce = base64.b64decode(header.nonce_b64, validate=True)
        ciphertext = base64.b64decode(envelope["ciphertext_b64"], validate=True)
    except Exception as exc:
        raise MDLIntegrityError(f"Corrupted base64 field in MDL bundle: {exc}") from exc

    if len(salt) != SALT_LEN or len(nonce) != NONCE_LEN or len(ciphertext) < 16:
        raise MDLIntegrityError("Invalid salt, nonce, or ciphertext length in MDL bundle")

    master_key = _derive_master_key(key=key, passphrase=passphrase, salt=salt, kdf=header.kdf)
    enc_key, mac_key = _derive_subkeys(master_key, salt)

    # 1. Fail-closed Encrypt-then-MAC verification (constant-time comparison).
    expected_hmac = _compute_outer_hmac(mac_key, header_bytes, nonce, ciphertext)
    provided_hmac = str(envelope["outer_hmac_hex"])
    if not hmac.compare_digest(expected_hmac, provided_hmac):
        _json_log(
            "mdl_verify_failed",
            reason="outer_hmac_mismatch",
            mission_id=header.mission_id,
            node_id=header.node_id,
        )
        raise MDLIntegrityError(
            "MDL outer HMAC-SHA256 verification failed (wrong key or tampered bundle)"
        )

    # 2. Inner AES-256-GCM authenticated decryption with canonical header as AAD.
    aesgcm = AESGCM(enc_key)
    try:
        plaintext = aesgcm.decrypt(nonce, ciphertext, header_bytes)
    except InvalidTag as exc:
        _json_log(
            "mdl_verify_failed",
            reason="aes_gcm_invalid_tag",
            mission_id=header.mission_id,
            node_id=header.node_id,
        )
        raise MDLAuthError("MDL AES-256-GCM tag verification failed") from exc

    # 3. Verify plaintext digest matches authenticated header.
    actual_sha256 = hashlib.sha256(plaintext).hexdigest()
    if not hmac.compare_digest(actual_sha256, header.payload_sha256):
        raise MDLIntegrityError("Decrypted MDL payload SHA-256 mismatch")

    try:
        manifest = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MDLSchemaError(f"Decrypted MDL payload is not valid JSON: {exc}") from exc

    validate_manifest_schema(manifest)

    # 4. Cross-check header metadata against decrypted body to prevent metadata spoofing.
    if (
        str(manifest["mission_id"]) != header.mission_id
        or str(manifest["node"]["node_id"]) != header.node_id
        or str(manifest["valid_from"]) != header.valid_from
        or str(manifest["expires_at"]) != header.expires_at
    ):
        raise MDLIntegrityError("MDL header metadata disagrees with decrypted manifest")

    # 5. Enforce UTC mission validity window (fail-closed).
    check_time = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    valid_from_dt = parse_utc_timestamp(header.valid_from)
    expires_at_dt = parse_utc_timestamp(header.expires_at)

    if check_time < valid_from_dt:
        _json_log(
            "mdl_verify_failed",
            reason="mission_not_yet_valid",
            mission_id=header.mission_id,
            valid_from=header.valid_from,
            checked_at=check_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        raise MDLNotYetValidError(
            f"Mission {header.mission_id} is not valid until {header.valid_from}"
        )

    if check_time > expires_at_dt:
        _json_log(
            "mdl_verify_failed",
            reason="mission_expired",
            mission_id=header.mission_id,
            expires_at=header.expires_at,
            checked_at=check_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        raise MDLExpiredError(
            f"Mission {header.mission_id} expired at {header.expires_at}"
        )

    verified_iso = check_time.strftime("%Y-%m-%dT%H:%M:%SZ")
    _json_log(
        "mdl_verified",
        mission_id=header.mission_id,
        node_id=header.node_id,
        verified_at_utc=verified_iso,
    )
    return UnpackedMDL(header=header, manifest=manifest, verified_at_utc=verified_iso)


def pack_mdl_file(
    manifest_path: str | Path,
    output_path: str | Path,
    *,
    key: bytes | None = None,
    passphrase: str | None = None,
) -> Path:
    """Load a YAML/JSON manifest file and write an encrypted .mdl bundle."""
    import yaml

    src = Path(manifest_path)
    manifest = yaml.safe_load(src.read_text(encoding="utf-8"))
    bundle_bytes = pack_mdl(manifest, key=key, passphrase=passphrase)
    dst = Path(output_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(bundle_bytes)
    return dst


def unpack_mdl_file(
    bundle_path: str | Path,
    *,
    key: bytes | None = None,
    passphrase: str | None = None,
    now_utc: datetime | None = None,
) -> UnpackedMDL:
    """Read, verify, and decrypt an .mdl file from disk."""
    raw = Path(bundle_path).read_bytes()
    return unpack_mdl(raw, key=key, passphrase=passphrase, now_utc=now_utc)
