#!/usr/bin/env python3
"""Cross-repo TS 38.340 §6.2 BAP Golden Vector Validator & Parity Checker.

Validates docs/iab/test_vectors/bap_pdus.json against an independent Python
TS 38.340 §6.2 reference codec (--self-test), and verifies bit-for-bit parity
against embedded vectors in OCUDU and Duranta unit/fuzz suites (--check).
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Any

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
VECTORS_FILE = WORKSPACE_ROOT / "docs" / "iab" / "test_vectors" / "bap_pdus.json"

REPO_VECTOR_FILES = (
    ("OCUDU unit tests", WORKSPACE_ROOT / "src/ocudu/tests/unittests/bap/bap_pdu_test.cpp"),
    ("OCUDU fuzz seeds", WORKSPACE_ROOT / "src/ocudu/tests/fuzz/bap/seeds.py"),
    ("Duranta unit tests", WORKSPACE_ROOT / "src/openairinterface5g/openair2/LAYER2/nr_bap/tests/test_nr_bap.cpp"),
)

MAX_BAP_ADDR = 1023
MAX_PATH_ID = 1023
MAX_AVAIL_KB = 0xFFFFFF
MAX_FC_ENTRIES = 64


# ---------------------------------------------------------------------------
# Independent 3GPP TS 38.340 §6.2 Reference Codec
# ---------------------------------------------------------------------------

def encode_bap_data_pdu(bap_addr: int, path_id: int, payload: bytes) -> bytes:
    if not (0 <= bap_addr <= MAX_BAP_ADDR):
        raise ValueError(f"invalid bap_addr {bap_addr}")
    if not (0 <= path_id <= MAX_PATH_ID):
        raise ValueError(f"invalid path_id {path_id}")
    b0 = 0x80 | ((bap_addr >> 6) & 0x0F)
    b1 = ((bap_addr & 0x3F) << 2) | ((path_id >> 8) & 0x03)
    b2 = path_id & 0xFF
    return bytes((b0, b1, b2)) + payload


def decode_bap_data_pdu(raw: bytes) -> tuple[str, int, int, bytes]:
    if len(raw) == 0:
        return ("empty_pdu", 0, 0, b"")
    if ((raw[0] >> 7) & 0x01) != 1:
        return ("not_a_data_pdu", 0, 0, b"")
    if len(raw) < 3:
        return ("truncated_header", 0, 0, b"")
    bap_addr = ((raw[0] & 0x0F) << 6) | ((raw[1] >> 2) & 0x3F)
    path_id = ((raw[1] & 0x03) << 8) | raw[2]
    return ("ok", bap_addr, path_id, raw[3:])


def encode_bap_ctrl_pdu(pdu_type: int, entries: list[dict[str, int]]) -> bytes:
    if pdu_type < 0 or pdu_type > 4:
        raise ValueError(f"unsupported TX ctrl pdu_type {pdu_type}")
    if len(entries) > MAX_FC_ENTRIES:
        raise ValueError(f"too many FC entries: {len(entries)}")

    hdr = bytes(((pdu_type & 0x0F) << 3,))
    if pdu_type == 0:
        if not entries:
            raise ValueError("type 0 FC requires >= 1 entry")
        out = bytearray(hdr)
        for ent in entries:
            ch_id = ent["bh_rlc_ch_id"]
            kb = ent["avail_buf_size_kb"]
            if not (0 <= ch_id <= 0xFFFF) or not (0 <= kb <= MAX_AVAIL_KB):
                raise ValueError(f"invalid type 0 entry: {ent}")
            out.extend(((ch_id >> 8) & 0xFF, ch_id & 0xFF, (kb >> 16) & 0xFF, (kb >> 8) & 0xFF, kb & 0xFF))
        return bytes(out)

    if pdu_type == 1:
        if not entries:
            raise ValueError("type 1 FC requires >= 1 entry")
        out = bytearray(hdr)
        for ent in entries:
            addr = ent["bap_addr"]
            path = ent["path_id"]
            kb = ent["avail_buf_size_kb"]
            if not (0 <= addr <= MAX_BAP_ADDR) or not (0 <= path <= MAX_PATH_ID) or not (0 <= kb <= MAX_AVAIL_KB):
                raise ValueError(f"invalid type 1 entry: {ent}")
            e0 = (addr >> 6) & 0x0F
            e1 = ((addr & 0x3F) << 2) | ((path >> 8) & 0x03)
            e2 = path & 0xFF
            out.extend((e0, e1, e2, (kb >> 16) & 0xFF, (kb >> 8) & 0xFF, kb & 0xFF))
        return bytes(out)

    if entries:
        raise ValueError(f"pdu_type {pdu_type} takes no entries")
    return hdr


def decode_bap_ctrl_pdu(raw: bytes) -> tuple[str, int, list[dict[str, int]]]:
    if len(raw) == 0:
        return ("empty_pdu", 0, [])
    if ((raw[0] >> 7) & 0x01) != 0:
        return ("not_a_ctrl_pdu", 0, [])
    pdu_type = (raw[0] >> 3) & 0x0F

    if pdu_type >= 5:
        return ("reserved_pdu_type", pdu_type, [])

    body = raw[1:]
    if pdu_type == 0:
        if len(body) < 5 or (len(body) % 5) != 0:
            return ("malformed_length", pdu_type, [])
        n = len(body) // 5
        if n > MAX_FC_ENTRIES:
            return ("too_many_entries", pdu_type, [])
        entries = []
        for i in range(n):
            off = i * 5
            ch_id = (body[off] << 8) | body[off + 1]
            kb = (body[off + 2] << 16) | (body[off + 3] << 8) | body[off + 4]
            entries.append({"bh_rlc_ch_id": ch_id, "avail_buf_size_kb": kb})
        return ("ok", pdu_type, entries)

    if pdu_type == 1:
        if len(body) < 6 or (len(body) % 6) != 0:
            return ("malformed_length", pdu_type, [])
        n = len(body) // 6
        if n > MAX_FC_ENTRIES:
            return ("too_many_entries", pdu_type, [])
        entries = []
        for i in range(n):
            off = i * 6
            addr = ((body[off] & 0x0F) << 6) | ((body[off + 1] >> 2) & 0x3F)
            path = ((body[off + 1] & 0x03) << 8) | body[off + 2]
            kb = (body[off + 3] << 16) | (body[off + 4] << 8) | body[off + 5]
            entries.append({"bap_addr": addr, "path_id": path, "avail_buf_size_kb": kb})
        return ("ok", pdu_type, entries)

    # pdu_type 2, 3, 4 are exact 1-octet PDUs
    if len(raw) != 1:
        return ("malformed_length", pdu_type, [])
    return ("ok", pdu_type, [])


# ---------------------------------------------------------------------------
# JSON Vector Self-Test
# ---------------------------------------------------------------------------

def validate_vectors_json(vectors_path: Path) -> tuple[dict[str, Any], list[str]]:
    errors: list[str] = []
    if not vectors_path.is_file():
        return ({}, [f"Missing vector file: {vectors_path}"])

    data = json.loads(vectors_path.read_text(encoding="utf-8"))
    vectors = data.get("vectors", [])
    neg_vectors = data.get("negative_vectors", [])

    if len(vectors) + len(neg_vectors) < 12:
        errors.append(f"Expected >= 12 vectors, found {len(vectors) + len(neg_vectors)}")

    for vec in vectors:
        name = vec["name"]
        kind = vec["kind"]
        raw = bytes.fromhex(vec["hex"])
        expected_status = vec.get("expected_status", "ok")
        rx_only = bool(vec.get("rx_only", False))

        if kind == "data":
            status, addr, path, payload = decode_bap_data_pdu(raw)
            if status != expected_status:
                errors.append(f"{name}: expected status {expected_status}, got {status}")
                continue
            if addr != vec["bap_addr"] or path != vec["path_id"] or payload.hex() != vec["payload_hex"]:
                errors.append(
                    f"{name}: decoded ({addr}, {path}, {payload.hex()}) != "
                    f"expected ({vec['bap_addr']}, {vec['path_id']}, {vec['payload_hex']})"
                )
            reencoded = encode_bap_data_pdu(vec["bap_addr"], vec["path_id"], bytes.fromhex(vec["payload_hex"]))
            expected_enc = vec.get("canonical_hex", vec["hex"]) if rx_only else vec["hex"]
            if reencoded.hex() != expected_enc:
                errors.append(f"{name}: encoded {reencoded.hex()} != expected {expected_enc}")

        elif kind == "control":
            status, pdu_type, entries = decode_bap_ctrl_pdu(raw)
            if status != expected_status:
                errors.append(f"{name}: expected status {expected_status}, got {status}")
                continue
            if pdu_type != vec["pdu_type"]:
                errors.append(f"{name}: decoded pdu_type {pdu_type} != {vec['pdu_type']}")
            if entries != vec.get("entries", []):
                errors.append(f"{name}: decoded entries {entries} != {vec.get('entries', [])}")
            if not rx_only and expected_status == "ok":
                reencoded = encode_bap_ctrl_pdu(vec["pdu_type"], vec.get("entries", []))
                if reencoded.hex() != vec["hex"]:
                    errors.append(f"{name}: encoded {reencoded.hex()} != {vec['hex']}")
            elif rx_only and expected_status == "ok" and "canonical_hex" in vec:
                reencoded = encode_bap_ctrl_pdu(vec["pdu_type"], vec.get("entries", []))
                if reencoded.hex() != vec["canonical_hex"]:
                    errors.append(f"{name}: canonical {reencoded.hex()} != {vec['canonical_hex']}")
        else:
            errors.append(f"{name}: unknown vector kind '{kind}'")

    for vec in neg_vectors:
        name = vec["name"]
        raw = bytes.fromhex(vec["hex"])
        expected_err = vec["expected_error"]
        kind = vec["pdu_kind"]

        if kind == "data":
            status, _, _, _ = decode_bap_data_pdu(raw)
        elif kind == "control":
            status, _, _ = decode_bap_ctrl_pdu(raw)
        else:
            s_d, _, _, _ = decode_bap_data_pdu(raw)
            s_c, _, _ = decode_bap_ctrl_pdu(raw)
            status = s_d if s_d == expected_err else s_c

        if status != expected_err:
            errors.append(f"{name}: expected error '{expected_err}', got '{status}'")

    return (data, errors)


# ---------------------------------------------------------------------------
# Cross-Repo Source Extraction
# ---------------------------------------------------------------------------

def _strip_cpp_comments(text: str) -> str:
    out: list[str] = []
    i = 0
    n = len(text)
    in_str = False
    in_chr = False
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
        elif in_chr:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_chr = False
            i += 1
        elif ch == '"':
            in_str = True
            out.append(ch)
            i += 1
        elif ch == "'":
            in_chr = True
            out.append(ch)
            i += 1
        elif ch == "/" and nxt == "/":
            while i < n and text[i] != "\n":
                i += 1
        elif ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def extract_cpp_hex_sequences(path: Path) -> set[str]:
    clean = _strip_cpp_comments(path.read_text(encoding="utf-8"))
    found: set[str] = set()

    # 1. Brace-enclosed hex byte lists: {0x80, 0x28, 0x03, ...}
    byte_list_re = re.compile(r"\{([^{}]*?0x[0-9a-fA-F]{1,2}[^{}]*?)\}", re.DOTALL)
    hex_tok_re = re.compile(r"\b0x([0-9a-fA-F]{1,2})\b")
    for m in byte_list_re.finditer(clean):
        inner = m.group(1).strip()
        parts = [p.strip() for p in inner.split(",") if p.strip()]
        if parts and all(re.fullmatch(r"0x[0-9a-fA-F]{1,2}(?:[uU])?", p) for p in parts):
            bs = bytes(int(hex_tok_re.match(p).group(1), 16) for p in parts)
            found.add(bs.hex())

    # 2. C++ string literals (including adjacent literal concatenation): "802803" "45b8..."
    # Remove whitespace between adjacent quotes first so concatenated literals fuse cleanly.
    fused = re.sub(r'"\s+"', "", clean)
    for m in re.finditer(r'"([0-9a-fA-F]*)"', fused):
        s = m.group(1).lower()
        if len(s) % 2 == 0:
            found.add(s)

    return found


def _eval_py_const(node: ast.AST) -> bytes | str | None:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (bytes, str)):
            return node.value
        return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _eval_py_const(node.left)
        right = _eval_py_const(node.right)
        if type(left) is type(right) and left is not None:
            return left + right  # type: ignore[operator]
    if isinstance(node, ast.Call):
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "fromhex"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in ("bytes", "bytearray")
            and len(node.args) == 1
        ):
            arg = _eval_py_const(node.args[0])
            if isinstance(arg, str):
                return bytes.fromhex(arg)
        if (
            isinstance(node.func, ast.Name)
            and node.func.id in ("bytes", "bytearray")
            and len(node.args) == 1
            and isinstance(node.args[0], (ast.List, ast.Tuple))
        ):
            elts = []
            for el in node.args[0].elts:
                if isinstance(el, ast.Constant) and isinstance(el.value, int) and 0 <= el.value <= 255:
                    elts.append(el.value)
                else:
                    return None
            return bytes(elts)
    return None


def extract_python_hex_sequences(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        val = _eval_py_const(node)
        if isinstance(val, bytes):
            found.add(val.hex())
        elif isinstance(val, str):
            s = re.sub(r"\s+", "", val).lower()
            if re.fullmatch(r"(?:[0-9a-f]{2})*", s):
                found.add(s)
    return found


def check_repo_parity(data: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    required_vectors = [v for v in data.get("vectors", []) if v.get("required_in_repos", True)]

    for label, path in REPO_VECTOR_FILES:
        if not path.is_file():
            errors.append(f"Missing {label} file: {path}")
            continue

        if path.suffix == ".py":
            seqs = extract_python_hex_sequences(path)
        else:
            seqs = extract_cpp_hex_sequences(path)

        for vec in required_vectors:
            hx = vec["hex"].lower()
            if hx not in seqs:
                errors.append(f"{label} ({path.relative_to(WORKSPACE_ROOT)}) missing vector '{vec['name']}' ({hx})")

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify TS 38.340 BAP golden test vectors and cross-repo parity.")
    parser.add_argument("--self-test", action="store_true", help="Validate bap_pdus.json against Python reference codec.")
    parser.add_argument("--check", action="store_true", help="Run self-test and check parity across OCUDU & Duranta repos.")
    parser.add_argument("--vectors", type=Path, default=VECTORS_FILE, help="Path to bap_pdus.json")
    args = parser.parse_args()

    if not args.self_test and not args.check:
        args.check = True

    data, errors = validate_vectors_json(args.vectors)
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    n_pos = len(data.get("vectors", []))
    n_neg = len(data.get("negative_vectors", []))
    print(f"BAP vector self-test OK: {n_pos} positive/reserved + {n_neg} negative vectors validated.")

    if args.check:
        parity_errors = check_repo_parity(data)
        if parity_errors:
            for err in parity_errors:
                print(f"ERROR: {err}", file=sys.stderr)
            return 1
        print(f"BAP cross-repo parity OK across {len(REPO_VECTOR_FILES)} test suites.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
