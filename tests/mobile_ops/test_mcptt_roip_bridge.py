"""Test suite for MOB-PACE-003 (3GPP MCPTT Floor Server, RoIP Gateway & CoT Compressor)."""

from __future__ import annotations

import socket
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from services.mcptt_roip_bridge import (  # noqa: E402
    CotCompressionError,
    CotCompressor,
    CotIntegrityError,
    FLAG_COR_SQUELCH,
    FLAG_PTT_ACTIVE,
    FloorCause,
    FloorMessage,
    FloorMessageType,
    McpttFloorServer,
    PttState,
    RadioPcmFrame,
    RoipConfig,
    RoipGateway,
    RtpPacket,
    compute_pcm16_rms,
    generate_pcm16_tone,
)
from services.pace_orchestrator import PaceEngine, PacePlanConfig, PaceTier  # noqa: E402

PACE_PLAN_YAML = REPO_ROOT / "configs" / "mobile" / "pace_plan.yml"


class FakeClock:
    def __init__(self, start: float = 500.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


# =============================================================================
# MOB-PACE-003 (Part A): 3GPP MCPTT Floor Control Server
# =============================================================================


def test_mob_pace_003_mcptt_floor_grant_taken_release_idle() -> None:
    """MOB-PACE-003: Standard talkgroup FLOOR_REQUEST -> FLOOR_GRANTED/TAKEN -> FLOOR_RELEASE -> IDLE."""
    clock = FakeClock()
    srv = McpttFloorServer(max_floor_duration_sec=30.0, clock=clock)
    srv.join_talkgroup("TG-ALPHA", "UE-1")
    srv.join_talkgroup("TG-ALPHA", "UE-2")
    srv.join_talkgroup("TG-ALPHA", "UE-3")

    msgs = srv.request_floor("TG-ALPHA", "UE-1", priority=10, ssrc=1001)
    by_recip = {m.recipient_id: m for m in msgs}
    assert by_recip["UE-1"].msg_type == FloorMessageType.FLOOR_GRANTED
    assert by_recip["UE-2"].msg_type == FloorMessageType.FLOOR_TAKEN
    assert by_recip["UE-3"].msg_type == FloorMessageType.FLOOR_TAKEN
    assert by_recip["UE-2"].sender_id == "UE-1"
    assert srv.get_active_speaker("TG-ALPHA") == "UE-1"

    rel = srv.release_floor("TG-ALPHA", "UE-1")
    assert all(m.msg_type == FloorMessageType.FLOOR_IDLE for m in rel)
    assert {m.recipient_id for m in rel} == {"UE-1", "UE-2", "UE-3"}
    assert srv.get_active_speaker("TG-ALPHA") is None


def test_mob_pace_003_mcptt_priority_queue_ordering() -> None:
    """MOB-PACE-003: Waiting speakers are promoted strictly by priority level (1=highest..15=lowest)."""
    clock = FakeClock()
    srv = McpttFloorServer(max_floor_duration_sec=30.0, clock=clock)
    srv.request_floor("TG-FIRES", "SPEAKER-A", priority=5, ssrc=100)

    # Routine user (prio 15) queues first, then higher-prio Squad Leader (prio 6) queues second
    q1 = srv.request_floor("TG-FIRES", "ROUTINE-B", priority=15, ssrc=200)
    assert q1[0].msg_type == FloorMessageType.FLOOR_QUEUE_POSITION_INFO
    assert q1[0].queue_position == 1

    q2 = srv.request_floor("TG-FIRES", "SQUAD-C", priority=6, ssrc=300)
    assert q2[0].msg_type == FloorMessageType.FLOOR_QUEUE_POSITION_INFO
    assert q2[0].queue_position == 1  # Jumped ahead of ROUTINE-B!

    # When SPEAKER-A releases, SQUAD-C (prio 6) MUST be granted before ROUTINE-B (prio 15)
    rel = srv.release_floor("TG-FIRES", "SPEAKER-A")
    granted = [m for m in rel if m.msg_type == FloorMessageType.FLOOR_GRANTED]
    assert len(granted) == 1
    assert granted[0].recipient_id == "SQUAD-C"
    assert srv.get_active_speaker("TG-FIRES") == "SQUAD-C"

    # When SQUAD-C releases, ROUTINE-B gets floor
    srv.release_floor("TG-FIRES", "SQUAD-C")
    assert srv.get_active_speaker("TG-FIRES") == "ROUTINE-B"


def test_mob_pace_003_mcptt_emergency_preemption() -> None:
    """MOB-PACE-003: Emergency Commander (prio 1) immediately revokes active Routine (prio 15) speaker."""
    clock = FakeClock()
    srv = McpttFloorServer(max_floor_duration_sec=30.0, clock=clock)
    srv.join_talkgroup("TG-CMD", "SOLDIER-1")
    srv.join_talkgroup("TG-CMD", "SOLDIER-2")
    srv.join_talkgroup("TG-CMD", "CMDR-6")

    # Routine speaker takes floor
    srv.request_floor("TG-CMD", "SOLDIER-1", priority=15, ssrc=1500)
    assert srv.get_active_speaker("TG-CMD") == "SOLDIER-1"

    # Emergency Commander sends FLOOR_REQUEST (priority 1, emergency=True) -> IMMEDIATE PREEMPTION!
    ev = srv.request_floor("TG-CMD", "CMDR-6", priority=1, ssrc=1001, emergency=True)
    revokes = [m for m in ev if m.msg_type == FloorMessageType.FLOOR_REVOKE]
    grants = [m for m in ev if m.msg_type == FloorMessageType.FLOOR_GRANTED]
    takens = [m for m in ev if m.msg_type == FloorMessageType.FLOOR_TAKEN]

    assert len(revokes) == 1
    assert revokes[0].recipient_id == "SOLDIER-1"
    assert revokes[0].cause == FloorCause.PREEMPTED_BY_HIGHER_PRIORITY

    assert len(grants) == 1
    assert grants[0].recipient_id == "CMDR-6"
    assert grants[0].emergency is True
    assert grants[0].preempted_user == "SOLDIER-1"

    assert {m.recipient_id for m in takens} == {"SOLDIER-1", "SOLDIER-2"}
    assert srv.get_active_speaker("TG-CMD") == "CMDR-6"
    assert srv.preemptions_total == 1

    # Equal-priority (priority=1) second Emergency user MUST NOT preempt active priority=1 speaker
    ev2 = srv.request_floor("TG-CMD", "MEDEVAC-1", priority=1, ssrc=1002, emergency=True)
    assert ev2[0].msg_type == FloorMessageType.FLOOR_QUEUE_POSITION_INFO
    assert srv.get_active_speaker("TG-CMD") == "CMDR-6"


def test_mob_pace_003_mcptt_late_entry_and_timeout_safety_guard() -> None:
    """MOB-PACE-003: Late-joining UE receives FLOOR_TAKEN(late_entry=True); hot-mic expires automatically."""
    clock = FakeClock()
    srv = McpttFloorServer(max_floor_duration_sec=20.0, clock=clock)
    srv.request_floor("TG-PATROL", "HOTMIC-UE", priority=12, ssrc=4001)
    srv.request_floor("TG-PATROL", "WAITING-UE", priority=10, ssrc=4002)

    clock.advance(7.5)
    # Late-entry member joins mid-transmission
    late_msgs = srv.join_talkgroup("TG-PATROL", "LATE-JOINER")
    assert len(late_msgs) == 1
    assert late_msgs[0].msg_type == FloorMessageType.FLOOR_TAKEN
    assert late_msgs[0].recipient_id == "LATE-JOINER"
    assert late_msgs[0].sender_id == "HOTMIC-UE"
    assert late_msgs[0].late_entry is True
    assert pytest.approx(late_msgs[0].duration_sec, abs=0.05) == 12.5

    # Advance past 20s max floor duration -> timeout guard revokes HOTMIC-UE and promotes WAITING-UE
    clock.advance(13.0)
    to_msgs = srv.check_timeouts("TG-PATROL")
    revokes = [m for m in to_msgs if m.msg_type == FloorMessageType.FLOOR_REVOKE]
    grants = [m for m in to_msgs if m.msg_type == FloorMessageType.FLOOR_GRANTED]
    assert len(revokes) == 1
    assert revokes[0].recipient_id == "HOTMIC-UE"
    assert revokes[0].cause == FloorCause.MAX_FLOOR_DURATION_EXCEEDED
    assert len(grants) == 1
    assert grants[0].recipient_id == "WAITING-UE"
    assert srv.get_active_speaker("TG-PATROL") == "WAITING-UE"
    assert srv.timeouts_total == 1


def test_mob_pace_003_mcptt_wire_codec_and_negative_inputs() -> None:
    """MOB-PACE-003: FloorMessage wire roundtrip & strict validation of invalid priority/non-holder release."""
    msg = FloorMessage(
        msg_type=FloorMessageType.FLOOR_REQUEST,
        talkgroup_id="TG-1",
        recipient_id="floor-server",
        sender_id="UE-9",
        priority=2,
        ssrc=999,
        emergency=True,
    )
    decoded = FloorMessage.from_bytes(msg.to_bytes())
    assert decoded.msg_type == msg.msg_type
    assert decoded.priority == 2
    assert decoded.emergency is True

    srv = McpttFloorServer(max_queue_size=1)
    with pytest.raises(ValueError):
        srv.request_floor("TG-1", "BAD-UE", priority=0)
    with pytest.raises(ValueError):
        srv.request_floor("TG-1", "BAD-UE", priority=16)

    # Wire handle_message with out-of-range priority returns FLOOR_DENY(INVALID_PRIORITY)
    bad_wire = FloorMessage(
        msg_type=FloorMessageType.FLOOR_REQUEST,
        talkgroup_id="TG-1",
        recipient_id="floor-server",
        sender_id="UE-BAD",
        priority=99,
    )
    res = srv.handle_message(bad_wire)
    assert res[0].msg_type == FloorMessageType.FLOOR_DENY
    assert res[0].cause == FloorCause.INVALID_PRIORITY

    # Non-holder release returns FLOOR_DENY(NOT_FLOOR_HOLDER)
    srv.request_floor("TG-1", "HOLDER", priority=10)
    deny = srv.release_floor("TG-1", "IMPOSTOR")
    assert deny[0].msg_type == FloorMessageType.FLOOR_DENY
    assert deny[0].cause == FloorCause.NOT_FLOOR_HOLDER


# =============================================================================
# MOB-PACE-003 (Part B): Cross-Waveform RoIP Gateway (Real Localhost UDP)
# =============================================================================


def _recv_udp_with_timeout(sock: socket.socket, timeout: float = 1.5) -> bytes:
    sock.settimeout(timeout)
    data, _ = sock.recvfrom(65535)
    return data


def test_mob_pace_003_roip_localhost_udp_5g_to_radio_ptt_and_hangover() -> None:
    """MOB-PACE-003: Real localhost UDP bridging 5G RTP -> Tactical Radio RoIP/PCM with PTT keying."""
    # Emulated 5G UE RTP peer and Legacy PRC-163 Radio UDP peer on ephemeral localhost ports
    ue_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ue_sock.bind(("127.0.0.1", 0))
    radio_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    radio_sock.bind(("127.0.0.1", 0))

    gw = RoipGateway(
        RoipConfig(
            talkgroup_id="TG-ROIP-1",
            channel_id=16301,
            radio_model="PRC-163",
            rtp_peer=ue_sock.getsockname(),
            radio_peer=radio_sock.getsockname(),
            vox_threshold_rms=300.0,
            ptt_hangover_sec=0.12,
            full_duplex=False,
        )
    )
    gw.start()
    try:
        pcm_voice = generate_pcm16_tone(freq_hz=1000.0, duration_ms=20, amplitude=10000)
        assert compute_pcm16_rms(pcm_voice) > 5000.0
        pcm_silence = b"\x00\x00" * 160

        # 1) Send silent 5G RTP frame -> VOX gated/dropped; radio PTT stays IDLE
        silent_rtp = RtpPacket(payload_type=11, sequence=1, timestamp=160, ssrc=0x11223344, payload=pcm_silence)
        ue_sock.sendto(silent_rtp.to_bytes(), gw.rtp_bind_addr)
        time.sleep(0.06)
        assert gw.frames_vox_dropped == 1
        assert gw.frames_5g_to_radio == 0
        assert gw.ptt_state == PttState.IDLE

        # 2) Send active voice 5G RTP frame -> keys PTT (RADIO_TX) and delivers RoIP/PCM frame over UDP
        voice_rtp = RtpPacket(payload_type=11, sequence=2, timestamp=320, ssrc=0x11223344, payload=pcm_voice)
        ue_sock.sendto(voice_rtp.to_bytes(), gw.rtp_bind_addr)

        raw_radio = _recv_udp_with_timeout(radio_sock)
        radio_frame = RadioPcmFrame.from_bytes(raw_radio)
        assert radio_frame.ptt_active is True
        assert radio_frame.channel_id == 16301
        assert radio_frame.payload == pcm_voice
        assert gw.ptt_key_events == 1
        assert gw.frames_5g_to_radio == 1

        # 3) Wait past ptt_hangover_sec -> gateway unkeys PTT cleanly and emits PTT=0 release frame
        raw_unkey = _recv_udp_with_timeout(radio_sock, timeout=1.5)
        unkey_frame = RadioPcmFrame.from_bytes(raw_unkey)
        assert unkey_frame.ptt_active is False
        assert unkey_frame.payload == b""
        assert gw.ptt_release_events >= 1
        assert gw.ptt_state == PttState.IDLE
    finally:
        gw.stop()
        ue_sock.close()
        radio_sock.close()


def test_mob_pace_003_roip_localhost_udp_radio_to_5g_squelch_and_full_duplex() -> None:
    """MOB-PACE-003: Real localhost UDP Radio -> 5G RTP bridging with COR/VOX squelch & full-duplex verification."""
    ue_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ue_sock.bind(("127.0.0.1", 0))
    radio_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    radio_sock.bind(("127.0.0.1", 0))

    gw = RoipGateway(
        RoipConfig(
            talkgroup_id="TG-ROIP-DUPLEX",
            channel_id=15299,
            radio_model="PRC-152A",
            rtp_peer=ue_sock.getsockname(),
            radio_peer=radio_sock.getsockname(),
            vox_threshold_rms=400.0,
            require_cor_squelch=True,
            ptt_hangover_sec=0.3,
            full_duplex=True,
        )
    )
    gw.start()
    try:
        pcm_radio_voice = generate_pcm16_tone(freq_hz=800.0, duration_ms=20, amplitude=9000)
        pcm_static = generate_pcm16_tone(freq_hz=400.0, duration_ms=20, amplitude=50)

        # 1) Frame without COR_SQUELCH flag -> dropped by squelch gate
        no_cor = RadioPcmFrame(flags=0, sequence=1, channel_id=15299, timestamp=160, payload=pcm_radio_voice)
        radio_sock.sendto(no_cor.to_bytes(), gw.radio_bind_addr)

        # 2) Frame with COR_SQUELCH open but sub-VOX static -> dropped by VOX gate
        low_vox = RadioPcmFrame(
            flags=FLAG_COR_SQUELCH, sequence=2, channel_id=15299, timestamp=320, payload=pcm_static
        )
        radio_sock.sendto(low_vox.to_bytes(), gw.radio_bind_addr)

        # 3) Corrupted CRC32 frame -> dropped as invalid
        bad_bytes = bytearray(no_cor.to_bytes())
        bad_bytes[-1] ^= 0xFF
        radio_sock.sendto(bytes(bad_bytes), gw.radio_bind_addr)

        time.sleep(0.08)
        assert gw.frames_squelch_dropped == 2
        assert gw.frames_invalid_dropped == 1
        assert gw.frames_radio_to_5g == 0

        # 4) Simultaneous full-duplex loopback test: Radio -> 5G AND 5G -> Radio concurrently!
        valid_radio = RadioPcmFrame(
            flags=FLAG_COR_SQUELCH, sequence=3, channel_id=15299, timestamp=480, payload=pcm_radio_voice
        )
        valid_5g = RtpPacket(
            payload_type=11, sequence=7, timestamp=640, ssrc=0xABCDEF01, payload=pcm_radio_voice
        )
        radio_sock.sendto(valid_radio.to_bytes(), gw.radio_bind_addr)
        ue_sock.sendto(valid_5g.to_bytes(), gw.rtp_bind_addr)

        recv_rtp = RtpPacket.from_bytes(_recv_udp_with_timeout(ue_sock))
        recv_radio = RadioPcmFrame.from_bytes(_recv_udp_with_timeout(radio_sock))

        assert recv_rtp.payload == pcm_radio_voice
        assert recv_rtp.timestamp == 480
        assert recv_radio.payload == pcm_radio_voice
        assert recv_radio.ptt_active is True
        assert gw.frames_radio_to_5g == 1
        assert gw.frames_5g_to_radio == 1
    finally:
        gw.stop()
        ue_sock.close()
        radio_sock.close()


# =============================================================================
# MOB-PACE-003 (Part C): Narrowband TAK CoT XML Compressor (>=70% Reduction)
# =============================================================================


SAMPLE_TAK_PLI_COT = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<event version="2.0" uid="ANDROID-7f3a91c2-4b01-9a8e" type="a-f-G-U-C-I" how="m-g" '
    'time="2026-12-30T17:40:00.000Z" start="2026-12-30T17:40:00.000Z" '
    'stale="2026-12-30T17:41:00.000Z">'
    '<point lat="35.138214" lon="-79.006412" hae="82.5" ce="10.0" le="15.0"/>'
    "<detail>"
    '<contact callsign="SABER-6" endpoint="*:-1:stcp"/>'
    '<__group name="Cyan" role="Team Lead"/>'
    '<takv device="Samsung Galaxy S23 Tactical" platform="ATAK-MIL" os="34" version="5.1.0.4"/>'
    '<track speed="1.45" course="127.8"/>'
    '<status battery="84"/>'
    '<precisionlocation geopointsrc="GPS" altsrc="DTED2"/>'
    '<uid Droid="SABER-6"/>'
    "<remarks>PACE=E Narrowband CoT Emergency Fires Burst — UTF8-Check: αβγ</remarks>"
    "</detail>"
    "</event>"
)


def test_mob_pace_003_cot_compressor_70pct_reduction_and_lossless_roundtrip() -> None:
    """MOB-PACE-003: CoT compressor achieves >=70% wire reduction with exact lossless XML roundtrip."""
    compressor = CotCompressor()

    # 1) Realistic ATAK PLI CoT with UTF-8 remarks
    wire_pli, stats_pli = compressor.compress_with_stats(SAMPLE_TAK_PLI_COT)
    assert stats_pli.reduction_pct >= 70.0, (
        f"Expected >=70% CoT compression, got {stats_pli.reduction_pct}% "
        f"({stats_pli.compressed_bytes}/{stats_pli.raw_bytes} bytes)"
    )
    restored_pli = compressor.decompress(wire_pli)
    assert restored_pli == SAMPLE_TAK_PLI_COT
    assert ET.fromstring(restored_pli).attrib["uid"] == "ANDROID-7f3a91c2-4b01-9a8e"

    # 2) PACE Orchestrator CoT Badge XML under Emergency Tier E
    cfg = PacePlanConfig.from_yaml(PACE_PLAN_YAML)
    engine = PaceEngine(cfg)
    engine.override_tier(PaceTier.EMERGENCY, reason="HF_ONLY", operator="S6")
    pace_badge_xml = engine.render_cot_pace_badge()

    wire_badge, stats_badge = compressor.compress_with_stats(pace_badge_xml)
    assert stats_badge.reduction_pct >= 70.0, (
        f"Expected >=70% PACE badge CoT compression, got {stats_badge.reduction_pct}% "
        f"({stats_badge.compressed_bytes}/{stats_badge.raw_bytes} bytes)"
    )
    assert compressor.decompress(wire_badge) == pace_badge_xml


def test_mob_pace_003_mcptt_queue_full_and_leave_talkgroup_promotion() -> None:
    """MOB-PACE-003: Enforces queue capacity limits and promotes queued caller if speaker leaves."""
    srv = McpttFloorServer(max_floor_duration_sec=30.0, max_queue_size=1)
    srv.request_floor("TG-Q", "SPK-1", priority=10)
    q1 = srv.request_floor("TG-Q", "WAIT-1", priority=10)
    assert q1[0].msg_type == FloorMessageType.FLOOR_QUEUE_POSITION_INFO
    assert q1[0].queue_position == 1

    # Queue full -> WAIT-2 denied cleanly
    q2 = srv.request_floor("TG-Q", "WAIT-2", priority=10)
    assert q2[0].msg_type == FloorMessageType.FLOOR_DENY
    assert q2[0].cause == FloorCause.QUEUE_FULL

    # Active speaker leaves talkgroup -> WAIT-1 automatically promoted to active speaker
    leave_msgs = srv.leave_talkgroup("TG-Q", "SPK-1")
    grants = [m for m in leave_msgs if m.msg_type == FloorMessageType.FLOOR_GRANTED]
    assert len(grants) == 1
    assert grants[0].recipient_id == "WAIT-1"
    assert srv.get_active_speaker("TG-Q") == "WAIT-1"


def test_mob_pace_003_roip_half_duplex_echo_and_ssrc_loopback_suppression() -> None:
    """MOB-PACE-003: Half-duplex RoIP suppresses radio RX echoes during RADIO_TX & own-SSRC loops."""
    ue_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ue_sock.bind(("127.0.0.1", 0))
    radio_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    radio_sock.bind(("127.0.0.1", 0))

    clock = FakeClock()
    gw = RoipGateway(
        RoipConfig(
            talkgroup_id="TG-HALF",
            channel_id=16701,
            radio_model="PRC-167",
            rtp_peer=ue_sock.getsockname(),
            radio_peer=radio_sock.getsockname(),
            gateway_ssrc=0x12345678,
            vox_threshold_rms=200.0,
            ptt_hangover_sec=0.5,
            full_duplex=False,
        ),
        clock=clock,
    )
    try:
        pcm = generate_pcm16_tone(freq_hz=900.0, duration_ms=20, amplitude=8000)

        # 1) Own-SSRC RTP packet looped back -> suppressed
        own_rtp = RtpPacket(payload_type=11, sequence=1, timestamp=160, ssrc=0x12345678, payload=pcm)
        assert gw.process_5g_rtp_datagram(own_rtp.to_bytes()) is None
        assert gw.frames_echo_suppressed == 1

        # 2) Valid 5G RTP packet keys RADIO_TX
        tx_rtp = RtpPacket(payload_type=11, sequence=2, timestamp=320, ssrc=0x99990001, payload=pcm)
        assert gw.process_5g_rtp_datagram(tx_rtp.to_bytes()) is not None
        assert gw.ptt_state == PttState.RADIO_TX

        # 3) While RADIO_TX is active in half-duplex mode, inbound radio frame is suppressed
        echo_radio = RadioPcmFrame(
            flags=FLAG_COR_SQUELCH, sequence=1, channel_id=16701, timestamp=320, payload=pcm
        )
        assert gw.process_radio_datagram(echo_radio.to_bytes()) is None
        assert gw.frames_echo_suppressed == 2

        # 4) Release PTT -> inbound radio frame now bridges cleanly to 5G RTP
        gw.release_ptt()
        assert gw.ptt_state == PttState.IDLE
        bridged = gw.process_radio_datagram(echo_radio.to_bytes())
        assert bridged is not None
        assert bridged.ssrc == 0x12345678
        assert gw.frames_radio_to_5g == 1
    finally:
        gw.stop()
        ue_sock.close()
        radio_sock.close()


def test_mob_pace_003_cot_compressor_crc32_integrity_and_security_rejection() -> None:
    """MOB-PACE-003 Security: Rejects bit-flips, CRC tampering, truncation, and XXE/DTD payloads."""
    compressor = CotCompressor()
    wire = compressor.compress(SAMPLE_TAK_PLI_COT)

    # 1) Flip single bit in CRC32 header field (byte 5) -> CotIntegrityError
    bad_crc = bytearray(wire)
    bad_crc[5] ^= 0x01
    with pytest.raises(CotIntegrityError):
        compressor.decompress(bytes(bad_crc))

    # 2) Flip single bit in compressed payload -> CotIntegrityError
    bad_payload = bytearray(wire)
    bad_payload[-2] ^= 0x04
    with pytest.raises(CotIntegrityError):
        compressor.decompress(bytes(bad_payload))

    # 3) Bad magic bytes -> CotIntegrityError
    bad_magic = b"XX" + wire[2:]
    with pytest.raises(CotIntegrityError):
        compressor.decompress(bad_magic)

    # 4) Truncated wire frame -> CotIntegrityError
    with pytest.raises(CotIntegrityError):
        compressor.decompress(wire[:6])

    # 5) XXE / DTD attack input -> CotCompressionError
    xxe_payload = '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><event>&xxe;</event>'
    with pytest.raises(CotCompressionError):
        compressor.compress(xxe_payload)

    # 6) Non-CoT XML root -> CotCompressionError
    with pytest.raises(CotCompressionError):
        compressor.compress("<not_cot><data>hello</data></not_cot>")
