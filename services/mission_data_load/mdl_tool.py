"""CLI tool for generating, inspecting, and verifying Encrypted Mission Data Loads (.mdl).

Requirement: MOB-OPS-001
Usage:
    python -m services.mission_data_load.mdl_tool keygen
    python -m services.mission_data_load.mdl_tool pack --manifest m.yml --output out.mdl --key-hex <hex>
    python -m services.mission_data_load.mdl_tool inspect --bundle out.mdl
    python -m services.mission_data_load.mdl_tool verify --bundle out.mdl --key-hex <hex>
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from services.mission_data_load.mdl_crypto import (
    MDLError,
    generate_mission_key,
    inspect_mdl_header,
    pack_mdl_file,
    parse_hex_key,
    parse_utc_timestamp,
    unpack_mdl_file,
)


def _load_key_args(args: argparse.Namespace) -> tuple[bytes | None, str | None]:
    if getattr(args, "key_file", None):
        key_hex = Path(args.key_file).read_text(encoding="utf-8").strip()
        return parse_hex_key(key_hex), None
    if getattr(args, "key_hex", None):
        return parse_hex_key(args.key_hex), None
    if getattr(args, "passphrase", None):
        return None, str(args.passphrase)
    raise MDLError("Must provide one of --key-hex, --key-file, or --passphrase")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mdl-tool",
        description="OCUDU Tactical 5G Encrypted Mission Data Load (MDL) CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("keygen", help="Generate a 256-bit hex AES-GCM mission key")

    p_pack = sub.add_parser("pack", help="Encrypt and sign a mission manifest YAML into .mdl")
    p_pack.add_argument("--manifest", required=True, help="Path to mission manifest YAML/JSON")
    p_pack.add_argument("--output", required=True, help="Output .mdl bundle file path")
    key_grp = p_pack.add_mutually_exclusive_group(required=True)
    key_grp.add_argument("--key-hex", help="64-hex-char 256-bit raw mission key")
    key_grp.add_argument("--key-file", help="Path to file containing 64-hex-char key")
    key_grp.add_argument("--passphrase", help="Mission passphrase (PBKDF2-HMAC-SHA256)")

    p_inspect = sub.add_parser("inspect", help="Inspect unencrypted MDL header metadata")
    p_inspect.add_argument("--bundle", required=True, help="Path to .mdl bundle")

    p_verify = sub.add_parser("verify", help="Verify HMAC, decrypt, and check validity window")
    p_verify.add_argument("--bundle", required=True, help="Path to .mdl bundle")
    v_grp = p_verify.add_mutually_exclusive_group(required=True)
    v_grp.add_argument("--key-hex", help="64-hex-char 256-bit raw mission key")
    v_grp.add_argument("--key-file", help="Path to file containing 64-hex-char key")
    v_grp.add_argument("--passphrase", help="Mission passphrase (PBKDF2-HMAC-SHA256)")
    p_verify.add_argument("--at-utc", default=None, help="Override UTC verification timestamp")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "keygen":
            key_hex = generate_mission_key().hex()
            print(json.dumps({"key_hex": key_hex, "bits": 256}, indent=2))
            return 0

        if args.command == "pack":
            key, passphrase = _load_key_args(args)
            out_path = pack_mdl_file(
                args.manifest, args.output, key=key, passphrase=passphrase
            )
            header = inspect_mdl_header(out_path.read_bytes())
            print(
                json.dumps(
                    {
                        "status": "packed",
                        "output": str(out_path),
                        "mission_id": header.mission_id,
                        "node_id": header.node_id,
                        "valid_from": header.valid_from,
                        "expires_at": header.expires_at,
                        "kdf": header.kdf,
                    },
                    indent=2,
                )
            )
            return 0

        if args.command == "inspect":
            header = inspect_mdl_header(Path(args.bundle).read_bytes())
            print(json.dumps(header.to_dict(), indent=2))
            return 0

        if args.command == "verify":
            key, passphrase = _load_key_args(args)
            now_dt = parse_utc_timestamp(args.at_utc) if args.at_utc else None
            unpacked = unpack_mdl_file(
                args.bundle, key=key, passphrase=passphrase, now_utc=now_dt
            )
            print(
                json.dumps(
                    {
                        "status": "verified",
                        "mission_id": unpacked.header.mission_id,
                        "node_id": unpacked.header.node_id,
                        "node_role": unpacked.header.node_role,
                        "verified_at_utc": unpacked.verified_at_utc,
                        "valid_from": unpacked.header.valid_from,
                        "expires_at": unpacked.header.expires_at,
                        "subscribers_count": len(unpacked.manifest["subscribers"]),
                        "escape_channels_count": len(
                            unpacked.manifest.get("rf", {}).get("escape_channels", [])
                        ),
                    },
                    indent=2,
                )
            )
            return 0

    except MDLError as exc:
        print(json.dumps({"status": "error", "error": type(exc).__name__, "detail": str(exc)}), file=sys.stderr)
        return 2

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
