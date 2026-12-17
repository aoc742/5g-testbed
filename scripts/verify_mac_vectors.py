#!/usr/bin/env python3
"""Cross-repo TS 38.321 eLCID & IAB MAC CE Golden Vector Validator & Parity Checker.

Validates docs/iab/test_vectors/mac_elcid_ces.json against an independent Python
TS 38.321 §6.1.2 / §6.1.3 reference codec (--self-test), and verifies bit-for-bit
parity against embedded vectors in OCUDU and Duranta unit tests (--check).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
VECTORS_FILE = WORKSPACE_ROOT / "docs" / "iab" / "test_vectors" / "mac_elcid_ces.json"

OCUDU_VECTOR_FILE = WORKSPACE_ROOT / "src/ocudu/tests/unittests/mac/iab_mac_elcid_ce_test.cpp"
DURANTA_VECTOR_FILE = WORKSPACE_ROOT / "src/openairinterface5g/openair2/LAYER2/NR_MAC_COMMON/tests/test_nr_mac_iab_ce.cpp"

REPO_VECTOR_FILES = (
    ("ocudu", "OCUDU unit tests", OCUDU_VECTOR_FILE),
    ("duranta", "Duranta unit tests", DURANTA_VECTOR_FILE),
)

LCID_EXT_2_OCTET = 33  # 0x21
LCID_EXT_1_OCTET = 34  # 0x22

MIN_BH_EXT_LCID = 320
MAX_BH_EXT_LCID = 65855

# TS 38.321 Table 6.2.1-1b (DL-SCH 1-octet eLCIDs: Index = 64 + Codepoint)
DL_ELCID_CASE7_TA_OFFSET = 242        # 0xF2, Index 306 (Case-7 TA Offset)
DL_ELCID_PROVIDED_GUARD_SYMBOLS = 254  # 0xFE, Index 318
DL_ELCID_TIMING_DELTA = 255            # 0xFF, Index 319

# TS 38.321 Table 6.2.1-2b (UL-SCH 1-octet eLCIDs: Index = 64 + Codepoint)
UL_ELCID_EXT_SHORT_TRUNC_BSR = 245     # 0xF5, Index 309 (fixed 2B)
UL_ELCID_EXT_LONG_TRUNC_BSR = 246      # 0xF6, Index 310 (var 32+K)
UL_ELCID_EXT_SHORT_BSR = 247           # 0xF7, Index 311 (fixed 2B)
UL_ELCID_EXT_LONG_BSR = 248            # 0xF8, Index 312 (var 32+K)
UL_ELCID_EXT_PREEMPTIVE_BSR = 249      # 0xF9, Index 313 (var 32+K)
UL_ELCID_DESIRED_GUARD_SYMBOLS = 254   # 0xFE, Index 318 (fixed 4B)
UL_ELCID_PREEMPTIVE_BSR = 255          # 0xFF, Index 319 (var 1+K)

DL_FIXED_CE_SIZES = {
    DL_ELCID_CASE7_TA_OFFSET: 2,
    DL_ELCID_PROVIDED_GUARD_SYMBOLS: 4,
    DL_ELCID_TIMING_DELTA: 2,
}

UL_FIXED_CE_SIZES = {
    UL_ELCID_EXT_SHORT_TRUNC_BSR: 2,
    UL_ELCID_EXT_SHORT_BSR: 2,
    UL_ELCID_DESIRED_GUARD_SYMBOLS: 4,
}

UL_VAR_CE_CODEPOINTS = {
    UL_ELCID_EXT_LONG_TRUNC_BSR,
    UL_ELCID_EXT_LONG_BSR,
    UL_ELCID_EXT_PREEMPTIVE_BSR,
    UL_ELCID_PREEMPTIVE_BSR,
}

EXT_256_LCG_VAR_CODEPOINTS = {
    UL_ELCID_EXT_LONG_TRUNC_BSR,
    UL_ELCID_EXT_LONG_BSR,
    UL_ELCID_EXT_PREEMPTIVE_BSR,
}


# ---------------------------------------------------------------------------
# Independent 3GPP TS 38.321 §6.1.2 / §6.1.3 Reference Codec
# ---------------------------------------------------------------------------

def encode_bh_elcid_subpdu(ext_lcid: int, payload: bytes) -> bytes:
    if not (MIN_BH_EXT_LCID <= ext_lcid <= MAX_BH_EXT_LCID):
        raise ValueError(f"invalid BH ext_lcid {ext_lcid}")
    if not (1 <= len(payload) <= 65535):
        raise ValueError(f"invalid BH SDU length {len(payload)}")
    wire_elcid = ext_lcid - MIN_BH_EXT_LCID
    elcid_hi = (wire_elcid >> 8) & 0xFF
    elcid_lo = wire_elcid & 0xFF
    if len(payload) <= 255:
        hdr = bytes((LCID_EXT_2_OCTET, elcid_hi, elcid_lo, len(payload)))
    else:
        hdr = bytes((0x40 | LCID_EXT_2_OCTET, elcid_hi, elcid_lo, (len(payload) >> 8) & 0xFF, len(payload) & 0xFF))
    return hdr + payload


def decode_bh_elcid_subpdu(raw: bytes) -> tuple[str, int, bytes, int]:
    if len(raw) < 4:
        return ("truncated_header", 0, b"", 0)
    if (raw[0] & 0x3F) != LCID_EXT_2_OCTET:
        return ("not_bh_elcid_subpdu", 0, b"", 0)
    f_bit = (raw[0] >> 6) & 0x01
    hdr_len = 5 if f_bit else 4
    if len(raw) < hdr_len:
        return ("truncated_header", 0, b"", 0)
    wire_elcid = (raw[1] << 8) | raw[2]
    ext_lcid = MIN_BH_EXT_LCID + wire_elcid
    sdu_len = ((raw[3] << 8) | raw[4]) if f_bit else raw[3]
    if sdu_len == 0:
        return ("zero_length_sdu", ext_lcid, b"", 0)
    if len(raw) < hdr_len + sdu_len:
        return ("payload_overrun", ext_lcid, b"", 0)
    return ("ok", ext_lcid, raw[hdr_len : hdr_len + sdu_len], hdr_len + sdu_len)


def encode_elcid1_subpdu(direction: str, codepoint: int, payload: bytes) -> bytes:
    if not (0 <= codepoint <= 255):
        raise ValueError(f"invalid codepoint {codepoint}")
    if direction == "dl":
        if codepoint not in DL_FIXED_CE_SIZES:
            raise ValueError(f"unsupported DL 1-oct eLCID codepoint {codepoint}")
        if len(payload) != DL_FIXED_CE_SIZES[codepoint]:
            raise ValueError(f"DL CE {codepoint} requires {DL_FIXED_CE_SIZES[codepoint]}B, got {len(payload)}")
        return bytes((LCID_EXT_1_OCTET, codepoint)) + payload
    if direction == "ul":
        if codepoint in UL_FIXED_CE_SIZES:
            if len(payload) != UL_FIXED_CE_SIZES[codepoint]:
                raise ValueError(f"UL fixed CE {codepoint} requires {UL_FIXED_CE_SIZES[codepoint]}B, got {len(payload)}")
            return bytes((LCID_EXT_1_OCTET, codepoint)) + payload
        if codepoint in UL_VAR_CE_CODEPOINTS:
            if not (1 <= len(payload) <= 65535):
                raise ValueError(f"invalid variable CE payload len {len(payload)}")
            if len(payload) <= 255:
                hdr = bytes((LCID_EXT_1_OCTET, codepoint, len(payload)))
            else:
                hdr = bytes((0x40 | LCID_EXT_1_OCTET, codepoint, (len(payload) >> 8) & 0xFF, len(payload) & 0xFF))
            return hdr + payload
        raise ValueError(f"unsupported UL 1-oct eLCID codepoint {codepoint}")
    raise ValueError(f"invalid direction {direction}")


def decode_elcid1_subpdu(direction: str, raw: bytes) -> tuple[str, int, bytes, int]:
    if len(raw) < 2:
        return ("truncated_header", 0, b"", 0)
    if (raw[0] & 0x3F) != LCID_EXT_1_OCTET:
        return ("not_elcid1_subpdu", 0, b"", 0)
    f_bit = (raw[0] >> 6) & 0x01
    cp = raw[1]
    fixed_map = DL_FIXED_CE_SIZES if direction == "dl" else UL_FIXED_CE_SIZES
    if cp in fixed_map:
        ce_len = fixed_map[cp]
        if len(raw) < 2 + ce_len:
            return ("payload_overrun", cp, b"", 0)
        return ("ok", cp, raw[2 : 2 + ce_len], 2 + ce_len)
    if direction == "ul" and cp in UL_VAR_CE_CODEPOINTS:
        hdr_len = 4 if f_bit else 3
        if len(raw) < hdr_len:
            return ("truncated_header", cp, b"", 0)
        ce_len = ((raw[2] << 8) | raw[3]) if f_bit else raw[2]
        if len(raw) < hdr_len + ce_len:
            return ("payload_overrun", cp, b"", 0)
        return ("ok", cp, raw[hdr_len : hdr_len + ce_len], hdr_len + ce_len)
    return ("unsupported_elcid", cp, b"", 0)


def encode_timing_delta_ce(t_delta: int) -> bytes:
    if not (0 <= t_delta <= 1199):
        raise ValueError(f"t_delta out of range: {t_delta}")
    return bytes(((t_delta >> 3) & 0xFF, (t_delta & 0x07) << 5))


def decode_timing_delta_ce(payload: bytes) -> tuple[str, int]:
    if len(payload) != 2:
        return ("invalid_ce_length", 0)
    t_delta = (payload[0] << 3) | ((payload[1] >> 5) & 0x07)
    if t_delta > 1199:
        return ("timing_delta_out_of_range", t_delta)
    return ("ok", t_delta)


def encode_case7_ta_offset_ce(t_offset_2: int) -> bytes:
    if not (0 <= t_offset_2 <= 1199):
        raise ValueError(f"t_offset_2 out of range: {t_offset_2}")
    return bytes(((t_offset_2 >> 3) & 0xFF, (t_offset_2 & 0x07) << 5))


def decode_case7_ta_offset_ce(payload: bytes) -> tuple[str, int]:
    if len(payload) != 2:
        return ("invalid_ce_length", 0)
    t_offset_2 = (payload[0] << 3) | ((payload[1] >> 5) & 0x07)
    if t_offset_2 > 1199:
        return ("case7_ta_offset_out_of_range", t_offset_2)
    return ("ok", t_offset_2)


def encode_guard_symbols_ce(serving_cell_id: int, scs: int, nmb_gs: list[int]) -> bytes:
    if not (0 <= serving_cell_id <= 31) or not (0 <= scs <= 3):
        raise ValueError(f"invalid cell_id={serving_cell_id} or scs={scs}")
    if len(nmb_gs) != 8 or any(not (0 <= g <= 4) for g in nmb_gs):
        raise ValueError(f"invalid nmb_gs={nmb_gs}")
    oct1 = ((serving_cell_id & 0x1F) << 2) | (scs & 0x03)
    oct2 = ((nmb_gs[0] & 0x07) << 5) | ((nmb_gs[1] & 0x07) << 2) | ((nmb_gs[2] >> 1) & 0x03)
    oct3 = ((nmb_gs[2] & 0x01) << 7) | ((nmb_gs[3] & 0x07) << 4) | ((nmb_gs[4] & 0x07) << 1) | ((nmb_gs[5] >> 2) & 0x01)
    oct4 = ((nmb_gs[5] & 0x03) << 6) | ((nmb_gs[6] & 0x07) << 3) | (nmb_gs[7] & 0x07)
    return bytes((oct1, oct2, oct3, oct4))


def decode_guard_symbols_ce(payload: bytes) -> tuple[str, dict[str, Any]]:
    if len(payload) != 4:
        return ("invalid_ce_length", {})
    o1, o2, o3, o4 = payload
    serving_cell_id = (o1 >> 2) & 0x1F
    scs = o1 & 0x03
    nmb_gs = [
        (o2 >> 5) & 0x07,
        (o2 >> 2) & 0x07,
        ((o2 & 0x03) << 1) | ((o3 >> 7) & 0x01),
        (o3 >> 4) & 0x07,
        (o3 >> 1) & 0x07,
        ((o3 & 0x01) << 2) | ((o4 >> 6) & 0x03),
        (o4 >> 3) & 0x07,
        o4 & 0x07,
    ]
    if any(g > 4 for g in nmb_gs):
        return ("reserved_nmb_gs", {"serving_cell_id": serving_cell_id, "scs": scs, "nmb_gs": nmb_gs})
    return ("ok", {"serving_cell_id": serving_cell_id, "scs": scs, "nmb_gs": nmb_gs})


def encode_preemptive_bsr_ce(reports: list[dict[str, int]]) -> bytes:
    by_lcg = {r["lcg_id"]: r["buffer_size"] for r in reports}
    bitmap = 0
    bs_bytes = bytearray()
    for lcg in range(8):
        if lcg in by_lcg:
            bs = by_lcg[lcg]
            if not (0 <= bs <= 255):
                raise ValueError(f"invalid buffer_size {bs}")
            bitmap |= 1 << lcg
            bs_bytes.append(bs)
    return bytes((bitmap,)) + bytes(bs_bytes)


def decode_preemptive_bsr_ce(payload: bytes) -> tuple[str, list[dict[str, int]]]:
    if len(payload) < 1:
        return ("invalid_ce_length", [])
    bitmap = payload[0]
    expected_count = bitmap.bit_count()
    if len(payload) != 1 + expected_count:
        return ("bitmap_length_mismatch", [])
    reports: list[dict[str, int]] = []
    idx = 1
    for lcg in range(8):
        if (bitmap >> lcg) & 0x01:
            reports.append({"lcg_id": lcg, "buffer_size": payload[idx]})
            idx += 1
    return ("ok", reports)


def encode_ext_bsr_ce(reports: list[dict[str, int]]) -> bytes:
    by_lcg = {r["lcg_id"]: r["buffer_size"] for r in reports}
    bitmap = bytearray(32)
    bs_bytes = bytearray()
    for lcg in range(256):
        if lcg in by_lcg:
            bs = by_lcg[lcg]
            if not (0 <= bs <= 255):
                raise ValueError(f"invalid buffer_size {bs}")
            bitmap[lcg // 8] |= 1 << (lcg % 8)
            bs_bytes.append(bs)
    return bytes(bitmap) + bytes(bs_bytes)


def decode_ext_bsr_ce(codepoint: int, payload: bytes) -> tuple[str, list[dict[str, int]]]:
    if codepoint not in EXT_256_LCG_VAR_CODEPOINTS:
        return ("not_a_var_len_ext_bsr", [])
    if len(payload) < 32:
        return ("invalid_ext_bsr_length", [])
    bitmap = payload[:32]
    pop = sum(b.bit_count() for b in bitmap)
    n_bs = len(payload) - 32
    if codepoint in (UL_ELCID_EXT_LONG_BSR, UL_ELCID_EXT_PREEMPTIVE_BSR):
        if n_bs != pop:
            return ("bitmap_length_mismatch", [])
    elif codepoint == UL_ELCID_EXT_LONG_TRUNC_BSR:
        if n_bs > pop:
            return ("bitmap_length_mismatch", [])
    reports: list[dict[str, int]] = []
    idx = 32
    for lcg in range(256):
        if (bitmap[lcg // 8] >> (lcg % 8)) & 0x01:
            if idx >= len(payload):
                break
            reports.append({"lcg_id": lcg, "buffer_size": payload[idx]})
            idx += 1
    return ("ok", reports)


def encode_ext_short_bsr_ce(lcg_id: int, buffer_size: int) -> bytes:
    if not (0 <= lcg_id <= 255) or not (0 <= buffer_size <= 255):
        raise ValueError("invalid ext short bsr args")
    return bytes((lcg_id, buffer_size))


def decode_ext_short_bsr_ce(payload: bytes) -> tuple[str, dict[str, int]]:
    if len(payload) != 2:
        return ("invalid_ce_length", {})
    return ("ok", {"lcg_id": payload[0], "buffer_size": payload[1]})


# ---------------------------------------------------------------------------
# JSON Vector Self-Test
# ---------------------------------------------------------------------------

def _decode_ce_by_kind(vec: dict[str, Any], payload: bytes) -> tuple[str, Any]:
    kind = vec["kind"]
    if kind == "timing_delta":
        return decode_timing_delta_ce(payload)
    if kind == "case7_ta_offset":
        return decode_case7_ta_offset_ce(payload)
    if kind in ("provided_guard_symbols", "desired_guard_symbols"):
        return decode_guard_symbols_ce(payload)
    if kind == "preemptive_bsr":
        return decode_preemptive_bsr_ce(payload)
    if kind in ("ext_long_bsr", "ext_long_trunc_bsr", "ext_preemptive_bsr"):
        return decode_ext_bsr_ce(vec["codepoint"], payload)
    if kind in ("ext_short_bsr", "ext_short_trunc_bsr"):
        return decode_ext_short_bsr_ce(payload)
    return (f"unknown_kind:{kind}", None)


def validate_vectors_json(vectors_path: Path) -> tuple[dict[str, Any], list[str]]:
    errors: list[str] = []
    if not vectors_path.is_file():
        return ({}, [f"Missing vector file: {vectors_path}"])

    data = json.loads(vectors_path.read_text(encoding="utf-8"))
    vectors = data.get("vectors", [])
    neg_vectors = data.get("negative_vectors", [])

    if len(vectors) < 10 or len(neg_vectors) < 8:
        errors.append(f"Expected >= 10 positive and >= 8 negative vectors, found {len(vectors)} + {len(neg_vectors)}")

    for vec in vectors:
        name = vec["name"]
        kind = vec["kind"]
        raw = bytes.fromhex(vec["hex"])

        if kind == "bh_sdu":
            status, ext_lcid, payload, total_len = decode_bh_elcid_subpdu(raw)
            if status != "ok" or total_len != len(raw):
                errors.append(f"{name}: decode_bh_elcid_subpdu failed ({status}, len={total_len}/{len(raw)})")
                continue
            if ext_lcid != vec["ext_lcid"] or payload.hex() != vec["payload_hex"]:
                errors.append(f"{name}: decoded ({ext_lcid}, {payload.hex()[:16]}...) mismatch")
            reenc = encode_bh_elcid_subpdu(vec["ext_lcid"], bytes.fromhex(vec["payload_hex"]))
            if reenc.hex() != vec["hex"]:
                errors.append(f"{name}: encoded {reenc.hex()[:24]}... != {vec['hex'][:24]}...")
        else:
            direction = vec["direction"]
            cp = vec["codepoint"]
            status, dec_cp, ce_payload, total_len = decode_elcid1_subpdu(direction, raw)
            if status != "ok" or dec_cp != cp or total_len != len(raw):
                errors.append(f"{name}: decode_elcid1_subpdu failed ({status}, cp={dec_cp}, len={total_len}/{len(raw)})")
                continue
            ce_status, dec_val = _decode_ce_by_kind(vec, ce_payload)
            if ce_status != "ok":
                errors.append(f"{name}: CE decode failed ({ce_status})")
                continue
            if kind == "timing_delta":
                if dec_val != vec["t_delta"]:
                    errors.append(f"{name}: t_delta {dec_val} != {vec['t_delta']}")
                enc_ce = encode_timing_delta_ce(vec["t_delta"])
            elif kind == "case7_ta_offset":
                if dec_val != vec["t_offset_2"]:
                    errors.append(f"{name}: t_offset_2 {dec_val} != {vec['t_offset_2']}")
                enc_ce = encode_case7_ta_offset_ce(vec["t_offset_2"])
            elif kind in ("provided_guard_symbols", "desired_guard_symbols"):
                exp_gs = {
                    "serving_cell_id": vec["serving_cell_id"],
                    "scs": vec["scs"],
                    "nmb_gs": vec["nmb_gs"],
                }
                if dec_val != exp_gs:
                    errors.append(f"{name}: guard symbols {dec_val} != {exp_gs}")
                enc_ce = encode_guard_symbols_ce(vec["serving_cell_id"], vec["scs"], vec["nmb_gs"])
            elif kind == "preemptive_bsr":
                if dec_val != vec["reports"]:
                    errors.append(f"{name}: preemptive BSR {dec_val} != {vec['reports']}")
                enc_ce = encode_preemptive_bsr_ce(vec["reports"])
            elif kind in ("ext_long_bsr", "ext_long_trunc_bsr", "ext_preemptive_bsr"):
                if dec_val != vec["reports"]:
                    errors.append(f"{name}: ext BSR len {len(dec_val)} != {len(vec['reports'])}")
                enc_ce = encode_ext_bsr_ce(vec["reports"])
            else:
                errors.append(f"{name}: unsupported positive kind '{kind}'")
                continue

            reenc = encode_elcid1_subpdu(direction, cp, enc_ce)
            if reenc.hex() != vec["hex"]:
                errors.append(f"{name}: encoded {reenc.hex()[:24]}... != {vec['hex'][:24]}...")

    for vec in neg_vectors:
        name = vec["name"]
        kind = vec["kind"]
        raw = bytes.fromhex(vec["hex"])
        expected_err = vec["expected_error"]

        if kind == "bh_sdu":
            status, _, _, _ = decode_bh_elcid_subpdu(raw)
        elif kind == "ext_short_bsr_non_var":
            # Must decode cleanly as fixed 2B Extended Short BSR AND fail 32B bitmap decoder.
            s_sub, cp, ce_payload, total_len = decode_elcid1_subpdu("ul", raw)
            if s_sub != "ok" or cp != UL_ELCID_EXT_SHORT_BSR or total_len != len(raw):
                errors.append(f"{name}: expected fixed 2B subpdu decode, got {s_sub} cp={cp}")
                continue
            s_short, short_val = decode_ext_short_bsr_ce(ce_payload)
            if s_short != "ok" or short_val != {"lcg_id": vec["lcg_id"], "buffer_size": vec["buffer_size"]}:
                errors.append(f"{name}: expected short BSR ({vec['lcg_id']}, {vec['buffer_size']}), got {s_short} {short_val}")
                continue
            status, _ = decode_ext_bsr_ce(cp, ce_payload)
        else:
            direction = vec["direction"]
            s_sub, cp, ce_payload, _ = decode_elcid1_subpdu(direction, raw)
            if s_sub != "ok":
                status = s_sub
            else:
                status, _ = _decode_ce_by_kind(vec, ce_payload)

        if status != expected_err:
            errors.append(f"{name}: expected error '{expected_err}', got '{status}'")

    return (data, errors)


# ---------------------------------------------------------------------------
# Cross-Repo C++ Source Hex Vector Extraction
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


def _expand_cpp_string_helpers(clean: str) -> str:
    # Expand repeat_hex("xx", N) -> "xxxx..."
    clean = re.sub(
        r'repeat_hex\(\s*"([0-9a-fA-F]+)"\s*,\s*(\d+)\s*\)',
        lambda m: '"' + (m.group(1).lower() * int(m.group(2))) + '"',
        clean,
    )
    # Expand std::string(N, 'c') -> "cccc..."
    clean = re.sub(
        r"std::string\(\s*(\d+)\s*,\s*'(.)'\s*\)",
        lambda m: '"' + (m.group(2) * int(m.group(1))) + '"',
        clean,
    )
    # Unwrap std::string("...") -> "..."
    clean = re.sub(
        r'std::string\(\s*"([^"]*)"\s*\)',
        lambda m: '"' + m.group(1) + '"',
        clean,
    )
    return clean


def extract_cpp_hex_sequences(path: Path) -> set[str]:
    clean = _strip_cpp_comments(path.read_text(encoding="utf-8"))
    expanded = _expand_cpp_string_helpers(clean)

    # Fuse adjacent string literals and string literal '+' concatenations repeatedly.
    prev = None
    fused = expanded
    while fused != prev:
        prev = fused
        fused = re.sub(r'"([0-9a-fA-F]*)"\s*(?:\+\s*)?"([0-9a-fA-F]*)"', lambda m: f'"{m.group(1)}{m.group(2)}"', fused)

    found: set[str] = set()
    for m in re.finditer(r'"([0-9a-fA-F]+)"', fused):
        s = m.group(1).lower()
        if len(s) % 2 == 0:
            found.add(s)

    # Also evaluate simple local accumulator blocks:
    # var += "..."; for (... < N; ...) { var += "..."; }
    acc_vars: dict[str, str] = {}
    lines = fused.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        m_add = re.fullmatch(r'([A-Za-z_]\w*)\s*\+=\s*"([0-9a-fA-F]+)"\s*;', line)
        if m_add:
            var, val = m_add.group(1), m_add.group(2).lower()
            acc_vars[var] = acc_vars.get(var, "") + val
            found.add(acc_vars[var])
            i += 1
            continue
        m_for = re.match(r'for\s*\([^;]*;\s*\w+\s*<\s*(\d+)\s*;[^)]*\)\s*\{?', line)
        if m_for and i + 1 < len(lines):
            count = int(m_for.group(1))
            body_line = lines[i + 1].strip()
            m_body = re.fullmatch(r'([A-Za-z_]\w*)\s*\+=\s*"([0-9a-fA-F]+)"\s*;', body_line)
            if m_body:
                var, val = m_body.group(1), m_body.group(2).lower()
                acc_vars[var] = acc_vars.get(var, "") + (val * count)
                found.add(acc_vars[var])
                i += 2
                continue
        i += 1

    return found


def check_repo_parity(data: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    pos_vectors = data.get("vectors", [])
    neg_vectors = data.get("negative_vectors", [])

    for repo_key, label, path in REPO_VECTOR_FILES:
        if not path.is_file():
            errors.append(f"Missing {label} file: {path}")
            continue

        seqs = extract_cpp_hex_sequences(path)

        for vec in pos_vectors:
            if not vec.get("required_in_repos", True):
                continue
            repos = vec.get("repos")
            if repos is not None and repo_key not in repos:
                continue
            hx = vec["hex"].lower()
            if hx not in seqs:
                errors.append(
                    f"{label} ({path.relative_to(WORKSPACE_ROOT)}) missing positive vector "
                    f"'{vec['name']}' ({hx[:24]}{'...' if len(hx) > 24 else ''})"
                )

        for vec in neg_vectors:
            if not vec.get("required_in_repos", True):
                continue
            repos = vec.get("repos")
            if repos is not None and repo_key not in repos:
                continue
            hx = vec["hex"].lower()
            alt_key = f"{repo_key}_hex"
            alt_hx = vec.get(alt_key, "").lower()
            if hx not in seqs and (not alt_hx or alt_hx not in seqs):
                errors.append(
                    f"{label} ({path.relative_to(WORKSPACE_ROOT)}) missing negative vector "
                    f"'{vec['name']}' ({hx[:24]}{'...' if len(hx) > 24 else ''})"
                )

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify TS 38.321 eLCID & IAB MAC CE golden vectors and parity.")
    parser.add_argument("--self-test", action="store_true", help="Validate mac_elcid_ces.json against Python codec.")
    parser.add_argument("--check", action="store_true", help="Run self-test and check parity across OCUDU & Duranta repos.")
    parser.add_argument("--vectors", type=Path, default=VECTORS_FILE, help="Path to mac_elcid_ces.json")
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
    print(f"MAC eLCID/CE vector self-test OK: {n_pos} positive + {n_neg} negative vectors validated.")

    if args.check:
        parity_errors = check_repo_parity(data)
        if parity_errors:
            for err in parity_errors:
                print(f"ERROR: {err}", file=sys.stderr)
            return 1
        print(f"MAC eLCID/CE cross-repo parity OK across {len(REPO_VECTOR_FILES)} test suites.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
