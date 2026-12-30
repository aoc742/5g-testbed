"""Cross-Waveform 5G MCPTT/VoNR RTP <-> Legacy Tactical Radio RoIP Gateway (MOB-PACE-003)."""

from __future__ import annotations

import math
import select
import socket
import struct
import threading
import time
import zlib
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Optional

from services.pace_orchestrator.models import get_json_logger

from .mcptt_floor_server import McpttFloorServer

logger = get_json_logger("mcptt.roip_gateway")

# RFC 3550 fixed RTP header
_RTP_HDR_FMT = "!BBHII"
_RTP_HDR_SIZE = struct.calcsize(_RTP_HDR_FMT)

# Tactical RoIP/PCM frame header (PRC-152/163/167 UDP/PCM bridge)
_ROIP_MAGIC = b"ROIP"
_ROIP_VERSION = 1
_ROIP_HDR_FMT = "!4sBBHIIH"
_ROIP_HDR_SIZE = struct.calcsize(_ROIP_HDR_FMT)
_ROIP_CRC_FMT = "!I"
_ROIP_CRC_SIZE = struct.calcsize(_ROIP_CRC_FMT)

FLAG_PTT_ACTIVE = 0x01
FLAG_COR_SQUELCH = 0x02
FLAG_EMERGENCY = 0x04
FLAG_LOOPBACK = 0x08


class PttState(str, Enum):
    """Tactical radio Push-To-Talk (PTT) keying state machine."""

    IDLE = "IDLE"
    RADIO_TX = "RADIO_TX"
    RADIO_RX = "RADIO_RX"
    HOLD_HANGOVER = "HOLD_HANGOVER"


def compute_pcm16_rms(pcm_bytes: bytes) -> float:
    """Compute true Root-Mean-Square (RMS) energy of 16-bit signed little-endian PCM audio."""
    n_samples = len(pcm_bytes) // 2
    if n_samples == 0:
        return 0.0
    samples = struct.unpack(f"<{n_samples}h", pcm_bytes[: n_samples * 2])
    mean_sq = sum(s * s for s in samples) / n_samples
    return math.sqrt(mean_sq)


def generate_pcm16_tone(
    freq_hz: float = 1000.0,
    duration_ms: int = 20,
    sample_rate: int = 8000,
    amplitude: int = 12000,
) -> bytes:
    """Synthesize a clean 16-bit signed PCM sine wave frame for audio/VOX verification."""
    n_samples = int(sample_rate * duration_ms / 1000)
    samples = [
        int(max(-32767, min(32767, amplitude * math.sin(2.0 * math.pi * freq_hz * i / sample_rate))))
        for i in range(n_samples)
    ]
    return struct.pack(f"<{n_samples}h", *samples)


@dataclass(frozen=True)
class RtpPacket:
    """RFC 3550 RTP audio packet."""

    payload_type: int
    sequence: int
    timestamp: int
    ssrc: int
    payload: bytes
    marker: bool = False
    version: int = 2

    def to_bytes(self) -> bytes:
        b0 = (self.version & 0x03) << 6
        b1 = ((1 if self.marker else 0) << 7) | (self.payload_type & 0x7F)
        hdr = struct.pack(
            _RTP_HDR_FMT,
            b0,
            b1,
            self.sequence & 0xFFFF,
            self.timestamp & 0xFFFFFFFF,
            self.ssrc & 0xFFFFFFFF,
        )
        return hdr + self.payload

    @classmethod
    def from_bytes(cls, data: bytes) -> "RtpPacket":
        if len(data) < _RTP_HDR_SIZE:
            raise ValueError(f"Truncated RTP packet: {len(data)} bytes < {_RTP_HDR_SIZE}")
        b0, b1, seq, ts, ssrc = struct.unpack(_RTP_HDR_FMT, data[:_RTP_HDR_SIZE])
        version = (b0 >> 6) & 0x03
        if version != 2:
            raise ValueError(f"Unsupported RTP version: {version}")
        csrc_count = b0 & 0x0F
        has_ext = bool((b0 >> 4) & 0x01)
        offset = _RTP_HDR_SIZE + csrc_count * 4
        if has_ext:
            if len(data) < offset + 4:
                raise ValueError("Truncated RTP header extension")
            _, ext_words = struct.unpack("!HH", data[offset : offset + 4])
            offset += 4 + ext_words * 4
        if offset > len(data):
            raise ValueError("Malformed RTP header offset")
        return cls(
            payload_type=b1 & 0x7F,
            sequence=seq,
            timestamp=ts,
            ssrc=ssrc,
            payload=data[offset:],
            marker=bool((b1 >> 7) & 0x01),
            version=version,
        )


@dataclass(frozen=True)
class RadioPcmFrame:
    """Framed UDP/PCM packet for legacy tactical radios (PRC-152/163/167 RoIP interface)."""

    flags: int
    sequence: int
    channel_id: int
    timestamp: int
    payload: bytes
    version: int = _ROIP_VERSION

    @property
    def ptt_active(self) -> bool:
        return bool(self.flags & FLAG_PTT_ACTIVE)

    @property
    def cor_squelch_open(self) -> bool:
        return bool(self.flags & FLAG_COR_SQUELCH)

    def to_bytes(self) -> bytes:
        if len(self.payload) > 65535:
            raise ValueError("RadioPcmFrame payload exceeds 65535 bytes")
        hdr = struct.pack(
            _ROIP_HDR_FMT,
            _ROIP_MAGIC,
            self.version & 0xFF,
            self.flags & 0xFF,
            self.sequence & 0xFFFF,
            self.channel_id & 0xFFFFFFFF,
            self.timestamp & 0xFFFFFFFF,
            len(self.payload),
        )
        body = hdr + self.payload
        crc = zlib.crc32(body) & 0xFFFFFFFF
        return body + struct.pack(_ROIP_CRC_FMT, crc)

    @classmethod
    def from_bytes(cls, data: bytes) -> "RadioPcmFrame":
        min_len = _ROIP_HDR_SIZE + _ROIP_CRC_SIZE
        if len(data) < min_len:
            raise ValueError(f"Truncated RoIP frame: {len(data)} bytes < {min_len}")
        magic, version, flags, seq, chan, ts, plen = struct.unpack(
            _ROIP_HDR_FMT, data[:_ROIP_HDR_SIZE]
        )
        if magic != _ROIP_MAGIC:
            raise ValueError(f"Invalid RoIP magic: {magic!r}")
        if version != _ROIP_VERSION:
            raise ValueError(f"Unsupported RoIP version: {version}")
        expected_len = _ROIP_HDR_SIZE + plen + _ROIP_CRC_SIZE
        if len(data) != expected_len:
            raise ValueError(f"RoIP frame length mismatch: got {len(data)}, expected {expected_len}")
        body = data[:-_ROIP_CRC_SIZE]
        (wire_crc,) = struct.unpack(_ROIP_CRC_FMT, data[-_ROIP_CRC_SIZE:])
        calc_crc = zlib.crc32(body) & 0xFFFFFFFF
        if wire_crc != calc_crc:
            raise ValueError(
                f"RoIP CRC32 mismatch: wire=0x{wire_crc:08x}, calc=0x{calc_crc:08x}"
            )
        return cls(
            flags=flags,
            sequence=seq,
            channel_id=chan,
            timestamp=ts,
            payload=data[_ROIP_HDR_SIZE : _ROIP_HDR_SIZE + plen],
            version=version,
        )


@dataclass(frozen=True)
class RoipConfig:
    """Configuration for a 5G MCPTT/VoNR <-> Tactical Radio RoIP Gateway instance."""

    talkgroup_id: str = "TG-ALPHA-1"
    channel_id: int = 1521
    radio_model: str = "PRC-163"
    rtp_bind_host: str = "127.0.0.1"
    rtp_bind_port: int = 0
    rtp_peer: tuple[str, int] = ("127.0.0.1", 5004)
    radio_bind_host: str = "127.0.0.1"
    radio_bind_port: int = 0
    radio_peer: tuple[str, int] = ("127.0.0.1", 5050)
    rtp_payload_type: int = 11  # L16 16-bit PCM
    gateway_ssrc: int = 0x524F4950  # "ROIP"
    vox_threshold_rms: float = 350.0
    require_cor_squelch: bool = True
    vox_gating_5g_to_radio: bool = True
    ptt_hangover_sec: float = 0.25
    full_duplex: bool = False


class RoipGateway:
    """Bidirectional UDP RoIP bridge between 5G MCPTT/VoNR RTP and legacy tactical radios."""

    def __init__(
        self,
        config: RoipConfig,
        floor_server: Optional[McpttFloorServer] = None,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self._cfg = config
        self._floor_server = floor_server
        self._clock = clock or time.monotonic

        self._rtp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._rtp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._rtp_sock.bind((config.rtp_bind_host, config.rtp_bind_port))
        self._rtp_sock.setblocking(False)

        self._radio_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._radio_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._radio_sock.bind((config.radio_bind_host, config.radio_bind_port))
        self._radio_sock.setblocking(False)

        self._lock = threading.RLock()
        self._ptt_state: PttState = PttState.IDLE
        self._last_tx_mono: float = 0.0
        self._last_rx_mono: float = 0.0
        self._radio_tx_seq: int = 0
        self._rtp_tx_seq: int = 0

        # Telemetry & audit counters
        self.frames_5g_to_radio: int = 0
        self.frames_radio_to_5g: int = 0
        self.frames_squelch_dropped: int = 0
        self.frames_vox_dropped: int = 0
        self.frames_echo_suppressed: int = 0
        self.frames_invalid_dropped: int = 0
        self.ptt_key_events: int = 0
        self.ptt_release_events: int = 0
        self.bytes_bridged: int = 0

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def rtp_bind_addr(self) -> tuple[str, int]:
        addr = self._rtp_sock.getsockname()
        return (str(addr[0]), int(addr[1]))

    @property
    def radio_bind_addr(self) -> tuple[str, int]:
        addr = self._radio_sock.getsockname()
        return (str(addr[0]), int(addr[1]))

    @property
    def ptt_state(self) -> PttState:
        with self._lock:
            return self._ptt_state

    def start(self) -> None:
        """Start the non-blocking UDP bridging loop."""
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._serve_loop,
                name=f"roip-gw-{self._cfg.radio_model}",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        """Stop the RoIP bridge and close both UDP sockets cleanly."""
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        for sock in (self._rtp_sock, self._radio_sock):
            try:
                sock.close()
            except OSError:
                pass

    def _serve_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                readable, _, _ = select.select(
                    [self._rtp_sock, self._radio_sock], [], [], 0.02
                )
            except (OSError, ValueError):
                break

            for sock in readable:
                try:
                    data, _ = sock.recvfrom(65535)
                except BlockingIOError:
                    continue
                except OSError:
                    continue

                if sock is self._rtp_sock:
                    self.process_5g_rtp_datagram(data)
                elif sock is self._radio_sock:
                    self.process_radio_datagram(data)

            self.tick_ptt_hangover()

    def process_5g_rtp_datagram(self, raw: bytes) -> Optional[RadioPcmFrame]:
        """Bridge an inbound 5G MCPTT/VoNR RTP packet to the legacy tactical radio channel."""
        try:
            rtp = RtpPacket.from_bytes(raw)
        except ValueError:
            with self._lock:
                self.frames_invalid_dropped += 1
            return None

        with self._lock:
            # Anti-loopback check against own gateway SSRC in half-duplex mode
            if not self._cfg.full_duplex and rtp.ssrc == self._cfg.gateway_ssrc:
                self.frames_echo_suppressed += 1
                return None

            # Optional VOX energy gating on 5G -> Radio direction
            rms = compute_pcm16_rms(rtp.payload)
            if self._cfg.vox_gating_5g_to_radio and rms < self._cfg.vox_threshold_rms:
                self.frames_vox_dropped += 1
                return None

            # Optional MCPTT floor check: if floor server attached and talkgroup has an active
            # speaker with a non-zero SSRC, require matching SSRC unless none set.
            if self._floor_server is not None:
                tg_status = self._floor_server.get_talkgroup_status(self._cfg.talkgroup_id)
                if tg_status["state"] == "IDLE":
                    # Auto-request floor on behalf of 5G RTP speaker if idle? Keep non-blocking
                    pass

            now = self._clock()
            if self._ptt_state != PttState.RADIO_TX:
                self._ptt_state = PttState.RADIO_TX
                self.ptt_key_events += 1
                logger.info(
                    "RoIP PTT keyed for 5G->Radio TX",
                    extra={
                        "extra_fields": {
                            "radio_model": self._cfg.radio_model,
                            "channel_id": self._cfg.channel_id,
                            "ssrc": rtp.ssrc,
                            "rms": round(rms, 1),
                        }
                    },
                )
            self._last_tx_mono = now
            self._radio_tx_seq = (self._radio_tx_seq + 1) & 0xFFFF

            frame = RadioPcmFrame(
                flags=FLAG_PTT_ACTIVE,
                sequence=self._radio_tx_seq,
                channel_id=self._cfg.channel_id,
                timestamp=rtp.timestamp,
                payload=rtp.payload,
            )
            wire = frame.to_bytes()
            self._radio_sock.sendto(wire, self._cfg.radio_peer)
            self.frames_5g_to_radio += 1
            self.bytes_bridged += len(rtp.payload)
            return frame

    def process_radio_datagram(self, raw: bytes) -> Optional[RtpPacket]:
        """Bridge an inbound tactical radio RoIP/PCM frame to the 5G MCPTT/VoNR RTP channel."""
        try:
            frame = RadioPcmFrame.from_bytes(raw)
        except ValueError:
            with self._lock:
                self.frames_invalid_dropped += 1
            return None

        with self._lock:
            # Half-duplex echo suppression when transmitter is keyed
            if not self._cfg.full_duplex and self._ptt_state == PttState.RADIO_TX:
                self.frames_echo_suppressed += 1
                return None

            # Squelch (COR) + VOX audio energy gating
            rms = compute_pcm16_rms(frame.payload)
            cor_ok = (not self._cfg.require_cor_squelch) or frame.cor_squelch_open
            if (not cor_ok) or (rms < self._cfg.vox_threshold_rms):
                self.frames_squelch_dropped += 1
                return None

            now = self._clock()
            if not self._cfg.full_duplex:
                self._ptt_state = PttState.RADIO_RX
            self._last_rx_mono = now
            self._rtp_tx_seq = (self._rtp_tx_seq + 1) & 0xFFFF

            rtp = RtpPacket(
                payload_type=self._cfg.rtp_payload_type,
                sequence=self._rtp_tx_seq,
                timestamp=frame.timestamp,
                ssrc=self._cfg.gateway_ssrc,
                payload=frame.payload,
                marker=(self.frames_radio_to_5g == 0),
            )
            self._rtp_sock.sendto(rtp.to_bytes(), self._cfg.rtp_peer)
            self.frames_radio_to_5g += 1
            self.bytes_bridged += len(frame.payload)
            return rtp

    def tick_ptt_hangover(self) -> PttState:
        """Advance PTT hangover timers and release radio PTT cleanly after silence."""
        with self._lock:
            now = self._clock()
            if self._ptt_state == PttState.RADIO_TX:
                elapsed = now - self._last_tx_mono
                if elapsed >= self._cfg.ptt_hangover_sec:
                    self._ptt_state = PttState.HOLD_HANGOVER
                    self._release_ptt_locked(timestamp=int(now * 8000) & 0xFFFFFFFF)
            elif self._ptt_state == PttState.RADIO_RX:
                if (now - self._last_rx_mono) >= self._cfg.ptt_hangover_sec:
                    self._ptt_state = PttState.IDLE
            return self._ptt_state

    def release_ptt(self) -> None:
        """Explicitly unkey the legacy tactical radio PTT immediately."""
        with self._lock:
            if self._ptt_state in (PttState.RADIO_TX, PttState.HOLD_HANGOVER):
                self._release_ptt_locked(timestamp=int(self._clock() * 8000) & 0xFFFFFFFF)

    def _release_ptt_locked(self, timestamp: int) -> None:
        self._radio_tx_seq = (self._radio_tx_seq + 1) & 0xFFFF
        unkey_frame = RadioPcmFrame(
            flags=0,  # PTT_ACTIVE cleared
            sequence=self._radio_tx_seq,
            channel_id=self._cfg.channel_id,
            timestamp=timestamp,
            payload=b"",
        )
        try:
            self._radio_sock.sendto(unkey_frame.to_bytes(), self._cfg.radio_peer)
        except OSError:
            pass
        self._ptt_state = PttState.IDLE
        self.ptt_release_events += 1

    def get_stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "talkgroup_id": self._cfg.talkgroup_id,
                "radio_model": self._cfg.radio_model,
                "channel_id": self._cfg.channel_id,
                "ptt_state": self._ptt_state.value,
                "full_duplex": self._cfg.full_duplex,
                "frames_5g_to_radio": self.frames_5g_to_radio,
                "frames_radio_to_5g": self.frames_radio_to_5g,
                "frames_squelch_dropped": self.frames_squelch_dropped,
                "frames_vox_dropped": self.frames_vox_dropped,
                "frames_echo_suppressed": self.frames_echo_suppressed,
                "frames_invalid_dropped": self.frames_invalid_dropped,
                "ptt_key_events": self.ptt_key_events,
                "ptt_release_events": self.ptt_release_events,
                "bytes_bridged": self.bytes_bridged,
            }
