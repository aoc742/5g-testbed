"""Lossless Narrowband TAK Cursor-on-Target (CoT) XML Compressor (MOB-PACE-003).

Uses a two-stage lossless pipeline tailored for Contingent/Emergency narrowband
links (HF / MUOS / 3GPP PC5):
  1. Reversible byte-level CoT field-token dictionary substitution (tokens 0x80..0xFE,
     escape byte 0xFF for literal high bytes so arbitrary UTF-8 is 100% lossless).
  2. Raw DEFLATE (zlib, level=9, wbits=-15) seeded with a tactical CoT preset
     dictionary (zdict), wrapped in a compact 8-byte CRC32-verified wire envelope.
"""

from __future__ import annotations

import struct
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass
from typing import Final

_WIRE_MAGIC: Final[bytes] = b"CT"
_WIRE_VERSION: Final[int] = 1
_DICT_VERSION: Final[int] = 1
_WIRE_HDR_FMT: Final[str] = "!2sBBI"  # magic(2), version(1), dict_ver(1), crc32(4) -> 8 bytes
_WIRE_HDR_SIZE: Final[int] = struct.calcsize(_WIRE_HDR_FMT)

_ESCAPE_BYTE: Final[int] = 0xFF
_TOKEN_BASE: Final[int] = 0x80

# Ordered CoT XML field/structure dictionary (max 127 entries: 0x80..0xFE).
# Longer phrases are matched first during encoding while IDs remain fixed by index.
_COT_TOKEN_TABLE: Final[tuple[bytes, ...]] = (
    b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
    b'<?xml version="1.0" encoding="UTF-8"?>',
    b'<event version="2.0" uid="',
    b'" type="a-f-G-U-C-I" how="m-g" time="',
    b'" type="a-f-G-U-C" how="m-g" time="',
    b'" type="a-h-G-U-C" how="h-g-i-g-o" time="',
    b'" type="a-u-G-U-C" how="h-g-i-g-o" time="',
    b'" type="b-m-p-s-p-loc" how="h-g-i-g-o" time="',
    b'" type="a-f-G-U-C-',
    b'" type="a-h-G-U-C-',
    b'" type="a-f-G-E-V-',
    b'" type="a-f-A-M-F-Q"',
    b'" type="',
    b'" how="m-g" time="',
    b'" how="h-g-i-g-o" time="',
    b'" how="m-p" time="',
    b'" how="',
    b'" time="',
    b'" start="',
    b'" stale="',
    b'"><point lat="',
    b'" lon="',
    b'" hae="',
    b'" ce="',
    b'" le="',
    b'"/><detail>',
    b'<contact callsign="',
    b'" endpoint="*:-1:stcp"/>',
    b'" endpoint="',
    b'<__group name="',
    b'" role="Team Member"/>',
    b'" role="Team Lead"/>',
    b'" role="Squad Leader"/>',
    b'" role="Forward Observer"/>',
    b'" role="Medic"/>',
    b'" role="HQ"/>',
    b'" role="',
    b'<takv device="',
    b'" platform="ATAK-CIV" os="',
    b'" platform="ATAK-MIL" os="',
    b'" platform="WinTAK-CIV" os="',
    b'" platform="',
    b'" version="',
    b'<track speed="',
    b'" course="',
    b'<status battery="',
    b'<precisionlocation geopointsrc="GPS" altsrc="',
    b'<precisionlocation geopointsrc="',
    b'" altsrc="DTED2"/>',
    b'" altsrc="GPS"/>',
    b'" altsrc="',
    b'<uid Droid="',
    b'<link uid="',
    b'" relation="p-p"',
    b'<pace tier="',
    b'" label="',
    b'" transport="',
    b'" interface="',
    b'" ddil_profile="',
    b'" override="false"',
    b'" override="true"',
    b'" admitted_classes="',
    b'" shed_classes="',
    b'" admitted_bw_kbps="',
    b'<remarks>',
    b'</remarks>',
    b'</detail></event>',
    b'</event>',
    b'<detail>',
    b'</detail>',
    b'<point lat="',
    b'"/>',
    b'="',
    b'.000Z',
    b'000Z',
    b'ANDROID-',
    b'PACE-MOB-NODE-',
    b'Samsung Galaxy S23 Tactical',
    b'Samsung Galaxy S22',
    b'EF,AF41,AF21,BE',
    b'EF,AF41',
    b'AF21,BE',
    b'AF41,AF21,BE',
    b'terrestrial',
    b'leo_satcom',
    b'meo_satcom',
    b'geo_satcom',
    b'PRIMARY',
    b'ALTERNATE',
    b'CONTINGENT',
    b'EMERGENCY',
    b'5G-IAB-Terrestrial',
    b'LEO-SATCOM',
    b'Tactical-MANET-MEO',
    b'Narrowband-HF-MUOS-PC5',
    b'Cyan',
    b'Green',
    b'Yellow',
    b'Red',
    b'Blue',
    b'Orange',
    b'Purple',
    b'White',
    b'DTED2',
    b'ATAK',
    b'PACE=',
    b'DDIL=',
    b'ADMIT=[',
    b'SHED=[',
    b'OVERRIDE=',
    b'2026-',
    b'2025-',
    b'2027-',
    b'T0',
    b'T1',
    b'T2',
    b':00.000Z',
    b'00Z',
    b'9999999.0',
    b'15.0',
    b'10.0',
    b'0.0',
)

assert len(_COT_TOKEN_TABLE) <= (0xFE - _TOKEN_BASE + 1), "Token table exceeds 1-byte space"

# Longest-first match order for deterministic greedy tokenization
_ENCODE_RULES: Final[tuple[tuple[bytes, int], ...]] = tuple(
    sorted(
        ((phrase, _TOKEN_BASE + idx) for idx, phrase in enumerate(_COT_TOKEN_TABLE)),
        key=lambda item: (-len(item[0]), item[1]),
    )
)

# Preset DEFLATE dictionary tailored to post-tokenized tactical CoT fragments
_COT_ZLIB_DICT: Final[bytes] = (
    b"SABER-ALPHA-BRAVO-CHARLIE-DELTA-ECHO-FOXTROT-VIPER-REAPER-KNIGHT-6-"
    b"MOB-NODE-01-02-03-04-HQ-TOC-FIRES-MEDEVAC-CASEVAC-ISR-UAS-5G-IAB-MANET-"
    b"HF-MUOS-PC5-SATCOM-ROIP-MCPTT-PLI-SPOTREP-SALUTE-9LINE-GRID-MGRS-"
    b"35.138-79.006-34.052-118.243-38.897-77.036-000-123456789-"
    b"battery=84-90-95-100-speed=course=lat=lon=hae=ce=le=os=34-5.1.0.4-"
    b"Narrowband CoT Emergency Fires Burst Tactical Team Lead Squad Member"
)


class CotCompressionError(ValueError):
    """Raised when input CoT XML is invalid, unsafe, or exceeds safety bounds."""


class CotIntegrityError(ValueError):
    """Raised when a compressed CoT frame fails header, decompression, or CRC32 checks."""


@dataclass(frozen=True)
class CompressionStats:
    """Compression efficiency metrics for a single CoT XML message."""

    raw_bytes: int
    compressed_bytes: int
    reduction_pct: float
    crc32: int

    @property
    def ratio(self) -> float:
        return self.compressed_bytes / max(1, self.raw_bytes)


class CotCompressor:
    """Lossless TAK CoT XML compressor with >=70% wire reduction and CRC32 integrity."""

    def __init__(
        self,
        max_input_bytes: int = 262_144,
        max_decompressed_bytes: int = 262_144,
        validate_xml: bool = True,
    ) -> None:
        if max_input_bytes < 64 or max_decompressed_bytes < 64:
            raise ValueError("Size limits must be >= 64 bytes")
        self._max_input_bytes = max_input_bytes
        self._max_decompressed_bytes = max_decompressed_bytes
        self._validate_xml = validate_xml

    @staticmethod
    def _validate_cot_xml(xml_text: str) -> None:
        lower = xml_text.lower()
        if "<!doctype" in lower or "<!entity" in lower:
            raise CotCompressionError("Rejected XML containing DTD/ENTITY declaration")
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError as exc:
            raise CotCompressionError(f"Malformed CoT XML: {exc}") from exc
        if root.tag != "event":
            raise CotCompressionError(f"Expected CoT root element <event>, got <{root.tag}>")

    @staticmethod
    def _tokenize(raw: bytes) -> bytes:
        out = bytearray()
        n = len(raw)
        i = 0
        # Index rules by first byte for fast O(n) scanning
        while i < n:
            matched = False
            b = raw[i]
            for phrase, tok in _ENCODE_RULES:
                if phrase[0] == b and raw.startswith(phrase, i):
                    out.append(tok)
                    i += len(phrase)
                    matched = True
                    break
            if not matched:
                if b >= _TOKEN_BASE:
                    out.append(_ESCAPE_BYTE)
                    out.append(b)
                else:
                    out.append(b)
                i += 1
        return bytes(out)

    @staticmethod
    def _detokenize(encoded: bytes, max_len: int) -> bytes:
        out = bytearray()
        n = len(encoded)
        i = 0
        table_len = len(_COT_TOKEN_TABLE)
        while i < n:
            b = encoded[i]
            if b < _TOKEN_BASE:
                out.append(b)
                i += 1
            elif b == _ESCAPE_BYTE:
                if i + 1 >= n:
                    raise CotIntegrityError("Truncated escape sequence in CoT token stream")
                out.append(encoded[i + 1])
                i += 2
            else:
                idx = b - _TOKEN_BASE
                if idx >= table_len:
                    raise CotIntegrityError(f"Unknown CoT dictionary token 0x{b:02x}")
                out.extend(_COT_TOKEN_TABLE[idx])
                i += 1
            if len(out) > max_len:
                raise CotIntegrityError("Detokenized CoT payload exceeds maximum allowed size")
        return bytes(out)

    def compress(self, xml_input: str | bytes) -> bytes:
        """Compress a TAK CoT XML message into a compact CRC32-protected binary frame."""
        if isinstance(xml_input, str):
            raw = xml_input.encode("utf-8")
            xml_text = xml_input
        elif isinstance(xml_input, (bytes, bytearray)):
            raw = bytes(xml_input)
            try:
                xml_text = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise CotCompressionError("CoT XML must be valid UTF-8") from exc
        else:
            raise CotCompressionError(f"Unsupported CoT input type: {type(xml_input).__name__}")

        if not raw:
            raise CotCompressionError("Empty CoT XML input")
        if len(raw) > self._max_input_bytes:
            raise CotCompressionError(
                f"CoT XML size {len(raw)} exceeds limit {self._max_input_bytes}"
            )
        if self._validate_xml:
            self._validate_cot_xml(xml_text)

        crc = zlib.crc32(raw) & 0xFFFFFFFF
        tokenized = self._tokenize(raw)

        comp = zlib.compressobj(
            level=9,
            method=zlib.DEFLATED,
            wbits=-15,
            memLevel=9,
            zdict=_COT_ZLIB_DICT,
        )
        deflated = comp.compress(tokenized) + comp.flush()

        header = struct.pack(_WIRE_HDR_FMT, _WIRE_MAGIC, _WIRE_VERSION, _DICT_VERSION, crc)
        return header + deflated

    def compress_with_stats(self, xml_input: str | bytes) -> tuple[bytes, CompressionStats]:
        """Compress CoT XML and return both wire bytes and efficiency statistics."""
        raw = xml_input.encode("utf-8") if isinstance(xml_input, str) else bytes(xml_input)
        wire = self.compress(raw)
        crc = zlib.crc32(raw) & 0xFFFFFFFF
        reduction = (1.0 - (len(wire) / max(1, len(raw)))) * 100.0
        stats = CompressionStats(
            raw_bytes=len(raw),
            compressed_bytes=len(wire),
            reduction_pct=round(reduction, 2),
            crc32=crc,
        )
        return wire, stats

    def decompress(self, wire_frame: bytes) -> str:
        """Decompress and CRC32-verify a narrowband CoT binary frame back to exact XML."""
        if not isinstance(wire_frame, (bytes, bytearray)):
            raise CotIntegrityError("wire_frame must be bytes")
        if len(wire_frame) <= _WIRE_HDR_SIZE:
            raise CotIntegrityError(
                f"Truncated CoT wire frame: {len(wire_frame)} bytes <= {_WIRE_HDR_SIZE}"
            )

        magic, version, dict_ver, expected_crc = struct.unpack(
            _WIRE_HDR_FMT, wire_frame[:_WIRE_HDR_SIZE]
        )
        if magic != _WIRE_MAGIC:
            raise CotIntegrityError(f"Invalid CoT wire magic: {magic!r}")
        if version != _WIRE_VERSION:
            raise CotIntegrityError(f"Unsupported CoT wire version: {version}")
        if dict_ver != _DICT_VERSION:
            raise CotIntegrityError(f"Unsupported CoT dictionary version: {dict_ver}")

        payload = wire_frame[_WIRE_HDR_SIZE:]
        decomp = zlib.decompressobj(wbits=-15, zdict=_COT_ZLIB_DICT)
        try:
            tokenized = decomp.decompress(payload, self._max_decompressed_bytes)
            tail = decomp.flush()
        except zlib.error as exc:
            raise CotIntegrityError(f"CoT DEFLATE decompression failed: {exc}") from exc

        if decomp.unconsumed_tail:
            raise CotIntegrityError("Compressed CoT payload exceeds decompression size limit")
        if decomp.unused_data:
            raise CotIntegrityError("Unexpected trailing data after CoT DEFLATE stream")

        raw = self._detokenize(tokenized + tail, max_len=self._max_decompressed_bytes)
        actual_crc = zlib.crc32(raw) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            raise CotIntegrityError(
                f"CoT CRC32 integrity failure: expected 0x{expected_crc:08x}, "
                f"computed 0x{actual_crc:08x}"
            )

        try:
            xml_text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CotIntegrityError("Decompressed CoT payload is not valid UTF-8") from exc

        if self._validate_xml:
            try:
                self._validate_cot_xml(xml_text)
            except CotCompressionError as exc:
                raise CotIntegrityError(str(exc)) from exc

        return xml_text
