"""Comprehensive verification suite for Mobile Ops Workstream 5:
- MOB-OPS-001: Encrypted Mission Data Load (MDL) & Zero-Touch Boot Provisioner
- MOB-OPS-002: Soldier Push-Button Battle-Drill C2 Console & TAK CoT 2.0 Overlay
- MOB-OPS-003: Immutable A/B Rollback & Autonomous Watchdog Recovery Manager
"""

from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import socket
import sys
import threading
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import pytest
import yaml

from services.mission_data_load import (
    MDLAuthError,
    MDLExpiredError,
    MDLIntegrityError,
    MDLNotYetValidError,
    MDLSchemaError,
    ProvisioningValidationError,
    generate_mission_key,
    inspect_mdl_header,
    pack_mdl,
    pack_mdl_file,
    provision_from_mdl,
    unpack_mdl,
)
from services.mission_data_load import mdl_tool, zero_touch_boot
from services.soldier_c2_console import (
    ABRecoveryManager,
    BattleDrillEngine,
    BattleDrillId,
    CommsOverlayState,
    MockOAMTransport,
    NodeContext,
    OAMAuthError,
    OAMCommandSigner,
    OAMCredential,
    OcuduOamClient,
    SoldierC2App,
    SoldierC2Server,
    TakCotEmitter,
    ZEROIZE_CONFIRM_PHRASE,
    ZeroizeConfirmationError,
    build_comms_status_cot,
    build_ew_alert_cot,
    build_watchdog_alarm_cot,
    compute_oam_hmac,
    verify_oam_hmac,
)
from services.soldier_c2_console import ab_recovery_manager as ab_cli

EXAMPLE_MANIFEST_PATH = REPO_ROOT / "configs" / "mobile" / "mission_manifest.example.yml"


def _load_example_manifest() -> dict[str, Any]:
    return yaml.safe_load(EXAMPLE_MANIFEST_PATH.read_text(encoding="utf-8"))


def _default_credentials() -> list[OAMCredential]:
    return [
        OAMCredential(actor="tak-monitor", role="viewer", secret="viewer-secret-01"),
        OAMCredential(actor="ew-ops", role="operator", secret="operator-secret-02"),
        OAMCredential(actor="sec-admin", role="admin", secret="admin-secret-03"),
    ]


def _http_request(
    url: str,
    *,
    method: str = "GET",
    json_body: dict[str, Any] | None = None,
) -> tuple[int, str, bytes]:
    data = json.dumps(json_body).encode("utf-8") if json_body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type", ""), exc.read()


# =============================================================================
# MOB-OPS-001: Encrypted Mission Data Load (MDL) & Zero-Touch Boot Provisioner
# =============================================================================


class TestMobOps001MissionDataLoad:
    """Tests for MOB-OPS-001: AES-256-GCM + HMAC-SHA256 MDL and zero-touch boot."""

    def test_mob_ops_001_aes256_gcm_roundtrip_raw_key_and_passphrase(self) -> None:
        manifest = _load_example_manifest()
        key = generate_mission_key()
        assert len(key) == 32

        now = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
        bundle = pack_mdl(manifest, key=key, now_utc=now)

        # Ciphertext must not leak plaintext subscriber secrets or OAM HMAC secrets.
        bundle_text = bundle.decode("utf-8")
        assert "EXAMPLE-ADMIN-HMAC-SECRET-CHANGE-PER-MISSION" not in bundle_text
        assert "63bfa50ee6523365ff14c1f45f88737d" not in bundle_text

        header = inspect_mdl_header(bundle)
        assert header.mission_id == manifest["mission_id"]
        assert header.node_id == manifest["node"]["node_id"]
        assert header.kdf == "hkdf-sha256-raw"

        unpacked = unpack_mdl(bundle, key=key, now_utc=now)
        assert unpacked.manifest == manifest
        assert unpacked.header.mission_id == manifest["mission_id"]

        # Also verify PBKDF2 passphrase mode.
        pass_bundle = pack_mdl(manifest, passphrase="tactical-mission-passphrase", now_utc=now)
        pass_unpacked = unpack_mdl(
            pass_bundle, passphrase="tactical-mission-passphrase", now_utc=now
        )
        assert pass_unpacked.header.kdf == "pbkdf2-hmac-sha256"
        assert pass_unpacked.manifest["mission_id"] == manifest["mission_id"]

    def test_mob_ops_001_wrong_key_fails_closed(self) -> None:
        manifest = _load_example_manifest()
        key_good = generate_mission_key()
        key_bad = generate_mission_key()
        now = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)

        bundle = pack_mdl(manifest, key=key_good, now_utc=now)
        with pytest.raises(MDLIntegrityError, match="HMAC-SHA256"):
            unpack_mdl(bundle, key=key_bad, now_utc=now)

    def test_mob_ops_001_ciphertext_and_header_tamper_rejected(self) -> None:
        manifest = _load_example_manifest()
        key = generate_mission_key()
        now = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
        bundle = pack_mdl(manifest, key=key, now_utc=now)
        envelope = json.loads(bundle.decode("utf-8"))

        # 1. Single bit flip inside AES-256-GCM ciphertext -> caught by outer HMAC-SHA256.
        ct_tampered = copy.deepcopy(envelope)
        ct_bytes = bytearray(base64.b64decode(ct_tampered["ciphertext_b64"]))
        ct_bytes[0] ^= 0x01
        ct_tampered["ciphertext_b64"] = base64.b64encode(bytes(ct_bytes)).decode("ascii")
        with pytest.raises(MDLIntegrityError):
            unpack_mdl(json.dumps(ct_tampered).encode("utf-8"), key=key, now_utc=now)

        # 2. Tamper unencrypted header field (extend expires_at) -> caught by outer HMAC + AAD.
        hdr_tampered = copy.deepcopy(envelope)
        hdr_tampered["header"]["expires_at"] = "2099-12-31T23:59:59Z"
        with pytest.raises(MDLIntegrityError):
            unpack_mdl(json.dumps(hdr_tampered).encode("utf-8"), key=key, now_utc=now)

        # 3. Defense-in-depth: even if outer HMAC were somehow recomputed with the MAC key,
        #    flipping a ciphertext bit STILL fails inner AES-256-GCM InvalidTag -> MDLAuthError.
        from services.mission_data_load.mdl_crypto import (
            _canonical_json_bytes,
            _compute_outer_hmac,
            _derive_subkeys,
        )

        salt = base64.b64decode(ct_tampered["header"]["salt_b64"])
        nonce = base64.b64decode(ct_tampered["header"]["nonce_b64"])
        _, mac_key = _derive_subkeys(key, salt)
        hdr_bytes = _canonical_json_bytes(ct_tampered["header"])
        ct_tampered["outer_hmac_hex"] = _compute_outer_hmac(
            mac_key, hdr_bytes, nonce, bytes(ct_bytes)
        )
        with pytest.raises(MDLAuthError, match="AES-256-GCM"):
            unpack_mdl(json.dumps(ct_tampered).encode("utf-8"), key=key, now_utc=now)

    def test_mob_ops_001_expired_and_not_yet_valid_mission_window_rejected(self) -> None:
        manifest = _load_example_manifest()
        manifest["valid_from"] = "2026-06-01T00:00:00Z"
        manifest["expires_at"] = "2026-06-02T00:00:00Z"
        key = generate_mission_key()
        bundle = pack_mdl(manifest, key=key)

        # Before mission start -> fail closed
        before_dt = datetime(2026, 5, 31, 23, 59, 59, tzinfo=timezone.utc)
        with pytest.raises(MDLNotYetValidError):
            unpack_mdl(bundle, key=key, now_utc=before_dt)

        # After mission expiry -> fail closed
        after_dt = datetime(2026, 6, 2, 0, 0, 1, tzinfo=timezone.utc)
        with pytest.raises(MDLExpiredError):
            unpack_mdl(bundle, key=key, now_utc=after_dt)

        # Inside window -> succeeds
        inside_dt = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
        unpacked = unpack_mdl(bundle, key=key, now_utc=inside_dt)
        assert unpacked.header.mission_id == manifest["mission_id"]

    def test_mob_ops_001_malformed_manifest_and_bundle_fail_closed(self) -> None:
        key = generate_mission_key()
        with pytest.raises(MDLSchemaError):
            pack_mdl({"mission_id": "INCOMPLETE"}, key=key)

        bad_window = _load_example_manifest()
        bad_window["valid_from"] = "2027-01-01T00:00:00Z"
        bad_window["expires_at"] = "2026-01-01T00:00:00Z"
        with pytest.raises(MDLSchemaError, match="expires_at"):
            pack_mdl(bad_window, key=key)

        with pytest.raises(MDLSchemaError):
            unpack_mdl(b"not-json-at-all", key=key)

    def test_mob_ops_001_zero_touch_boot_renders_valid_ocudu_defense_configs(
        self, tmp_path: Path
    ) -> None:
        key = generate_mission_key()
        bundle_path = tmp_path / "mission_alpha.mdl"
        out_dir = tmp_path / "runtime_cfg"
        pack_mdl_file(EXAMPLE_MANIFEST_PATH, bundle_path, key=key)

        # Dry-run validation hook succeeds when returning 0.
        validate_ok = f"{sys.executable} -c \"import sys, pathlib; assert pathlib.Path(sys.argv[1]).exists()\" {{cu_cp_yml}}"
        result = provision_from_mdl(
            bundle_path,
            out_dir,
            key=key,
            now_utc=datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc),
            validate_cmd=validate_ok,
        )
        assert result.validation_passed is True
        assert result.validation_returncode == 0
        assert result.cu_cp_yml.exists()
        assert result.du_yml.exists()
        assert result.pace_plan_yml.exists()
        assert result.subscribers_json.exists()
        assert result.boot_receipt_json.exists()

        # Verify rendered CU-CP YAML contains OCUDU defense security, DDIL, Aether SD=66051, and OAM HMAC.
        cu_cp = yaml.safe_load(result.cu_cp_yml.read_text(encoding="utf-8"))
        assert cu_cp["gnb_id"] == 411
        assert cu_cp["cu_cp"]["security"]["crypto_profile"] == "cnsa_2_0"
        assert cu_cp["cu_cp"]["security"]["nea_pref_list"] == "nea2"
        assert cu_cp["cu_cp"]["security"]["nia_pref_list"] == "nia2"
        assert cu_cp["cu_cp"]["security"]["redact_keys_in_logs"] is True
        assert cu_cp["cu_cp"]["ddil"]["amf_holdover_enabled"] is True
        assert cu_cp["cu_cp"]["ddil"]["transport_profile"] == "leo_satcom"
        assert cu_cp["cu_cp"]["amf"]["supported_tracking_areas"][0]["plmn_list"][0]["tai_slice_support_list"][0]["sd"] == 66051
        assert cu_cp["remote_control"]["auth_enabled"] is True
        assert any(e.startswith("ew-ops:operator:") for e in cu_cp["remote_control"]["role_hmac_secrets"])
        assert any(e.startswith("sec-admin:admin:") for e in cu_cp["remote_control"]["role_hmac_secrets"])

        # Verify rendered DU YAML contains tactical spectrum presets, escape channels, TDD preset, and OAM HMAC.
        du = yaml.safe_load(result.du_yml.read_text(encoding="utf-8"))
        assert du["tactical_band_presets"] == ["nato_band_iv", "dod_s_band"]
        assert du["cell_cfg"]["band"] == 504
        assert du["cell_cfg"]["dl_arfcn"] == 707000
        assert du["cell_cfg"]["slicing"][0]["sd"] == 66051
        assert du["cell_cfg"]["tdd_ul_dl_cfg"]["preset"] == "balanced_tactical_5ms"
        assert len(du["antijam"]["escape_channels"]) == 3
        assert du["remote_control"]["auth_enabled"] is True

        # Verify PACE plan & boot receipt.
        pace = yaml.safe_load(result.pace_plan_yml.read_text(encoding="utf-8"))
        assert pace["tak_server"]["host"] == "tak-server"
        assert pace["tak_server"]["port"] == 8087
        assert pace["pace_plan"]["primary"]["tier"] == "P"

        # Validation hook returning non-zero must fail closed.
        validate_fail = f"{sys.executable} -c \"import sys; sys.exit(42)\""
        with pytest.raises(ProvisioningValidationError, match="42"):
            provision_from_mdl(
                bundle_path,
                tmp_path / "runtime_fail",
                key=key,
                now_utc=datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc),
                validate_cmd=validate_fail,
            )

    def test_mob_ops_001_cli_tools_end_to_end(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        assert mdl_tool.main(["keygen"]) == 0
        key_hex = json.loads(capsys.readouterr().out)["key_hex"]
        assert len(key_hex) == 64

        bundle_path = tmp_path / "cli_bundle.mdl"
        assert (
            mdl_tool.main(
                [
                    "pack",
                    "--manifest",
                    str(EXAMPLE_MANIFEST_PATH),
                    "--output",
                    str(bundle_path),
                    "--key-hex",
                    key_hex,
                ]
            )
            == 0
        )
        assert mdl_tool.main(["inspect", "--bundle", str(bundle_path)]) == 0
        assert (
            mdl_tool.main(
                [
                    "verify",
                    "--bundle",
                    str(bundle_path),
                    "--key-hex",
                    key_hex,
                    "--at-utc",
                    "2026-06-15T12:00:00Z",
                ]
            )
            == 0
        )
        assert (
            zero_touch_boot.main(
                [
                    "--bundle",
                    str(bundle_path),
                    "--out-dir",
                    str(tmp_path / "cli_out"),
                    "--key-hex",
                    key_hex,
                    "--at-utc",
                    "2026-06-15T12:00:00Z",
                ]
            )
            == 0
        )
        assert (tmp_path / "cli_out" / "cu_cp.yml").exists()


# =============================================================================
# MOB-OPS-002: Soldier Battle-Drill C2 Console, DEF-OAM-001 HMAC & TAK CoT 2.0
# =============================================================================


class TestMobOps002SoldierC2AndTakOverlay:
    """Tests for MOB-OPS-002: Battle-Drills, exact HMAC-SHA256, TAK CoT 2.0, HTTP C2 server."""

    def test_mob_ops_002_exact_def_oam_001_hmac_formula_and_audit_redaction(self) -> None:
        secret = "operator-secret-02"
        cmd = "emcon_set"
        ts_ms = 1798603200000

        # Verify exact DEF-OAM-001 formula: HMAC_SHA256(secret, f"{cmd}:{timestamp_ms}")
        expected = hmac.new(
            secret.encode("utf-8"), f"{cmd}:{ts_ms}".encode("utf-8"), hashlib.sha256
        ).hexdigest()
        actual = compute_oam_hmac(secret, cmd, ts_ms)
        assert actual == expected
        assert len(actual) == 64

        ok, reason = verify_oam_hmac(secret, cmd, ts_ms, actual, now_ms=ts_ms + 5000)
        assert ok is True and reason == "ok"

        # Replay outside 30 s skew window rejected.
        ok_skew, reason_skew = verify_oam_hmac(secret, cmd, ts_ms, actual, now_ms=ts_ms + 45_000)
        assert ok_skew is False and reason_skew == "timestamp_skew_exceeded"

        # RBAC check: viewer actor cannot sign operator command.
        creds = _default_credentials()
        signer = OAMCommandSigner(creds, clock_ms=lambda: ts_ms)
        with pytest.raises(OAMAuthError):
            signer.sign({"cmd": "emcon_set", "mode": "active"}, actor="tak-monitor")

        # Audit log must never contain raw HMAC signature.
        transport = MockOAMTransport(credentials=creds, clock_ms=lambda: ts_ms)
        client = OcuduOamClient(signer=signer, transport=transport)
        client.execute({"cmd": "emcon_set", "mode": "rx_only_silent", "holdover_ms": 30000})
        assert len(client.audit_log) == 1
        assert client.audit_log[0]["request"]["hmac"] == "[REDACTED]"

    def test_mob_ops_002_all_5_battle_drills_signed_and_zeroize_two_step_guard(self) -> None:
        now_ms = 1798603200000
        sim_clock = [100.0]
        creds = _default_credentials()
        cred_by_actor = {c.actor: c for c in creds}

        signer = OAMCommandSigner(creds, clock_ms=lambda: now_ms)
        transport = MockOAMTransport(credentials=creds, clock_ms=lambda: now_ms)
        client = OcuduOamClient(signer=signer, transport=transport)
        engine = BattleDrillEngine(client, clock_s=lambda: sim_clock[0], challenge_ttl_s=30.0)

        # Execute the 4 standard one-tap drills and verify every dispatched command's HMAC-SHA256.
        standard_drills = (
            (BattleDrillId.CONVOY_OTM, "active", "P"),
            (BattleDrillId.EMCON_SILENT_APPROACH, "rx_only_silent", "E"),
            (BattleDrillId.ISR_SURGE, "active", "P"),
            (BattleDrillId.FOB_OVERWATCH, "tx_minimal_beacon", "P"),
        )
        observed_cmds: set[str] = set()
        for drill_id, expected_emcon, expected_pace in standard_drills:
            before_count = len(transport.sent_commands)
            report = engine.execute_drill(drill_id)
            assert report.drill_id == drill_id.value
            assert report.pace_policy["target_tier"] == expected_pace
            assert transport.state["emcon_mode"] == expected_emcon

            new_cmds = transport.sent_commands[before_count:]
            assert len(new_cmds) >= 5
            for signed_cmd in new_cmds:
                observed_cmds.add(signed_cmd["cmd"])
                actor_secret = cred_by_actor[signed_cmd["actor"]].secret
                expected_hmac = hmac.new(
                    actor_secret.encode("utf-8"),
                    f"{signed_cmd['cmd']}:{signed_cmd['timestamp_ms']}".encode("utf-8"),
                    hashlib.sha256,
                ).hexdigest()
                assert signed_cmd["hmac"] == expected_hmac

        # Ensure all required OCUDU defense command types are exercised across the drills.
        for req_cmd in (
            "emcon_set",
            "lpi_set",
            "stealth_power_set",
            "antijam_notch_set",
            "uac_barring_set",
            "ooda_policy_set",
        ):
            assert req_cmd in observed_cmds

        # 5th drill: emergency_zeroize MUST refuse unconfirmed / invalid invocations.
        sent_before_zeroize = len(transport.sent_commands)
        with pytest.raises(ZeroizeConfirmationError):
            engine.execute_drill(BattleDrillId.EMERGENCY_ZEROIZE)
        with pytest.raises(ZeroizeConfirmationError):
            engine.execute_drill(BattleDrillId.EMERGENCY_ZEROIZE, confirm=True)

        # Step 1: request challenge, test wrong token & wrong phrase rejection.
        challenge = engine.request_zeroize_challenge()
        with pytest.raises(ZeroizeConfirmationError):
            engine.execute_drill(
                BattleDrillId.EMERGENCY_ZEROIZE,
                confirm=True,
                confirm_token="wrong-token",
                confirm_phrase=ZEROIZE_CONFIRM_PHRASE,
            )
        with pytest.raises(ZeroizeConfirmationError):
            engine.execute_drill(
                BattleDrillId.EMERGENCY_ZEROIZE,
                confirm=True,
                confirm_token=challenge.confirm_token,
                confirm_phrase="WRONG-PHRASE",
            )

        # Test challenge expiry rejection.
        sim_clock[0] += 35.0
        with pytest.raises(ZeroizeConfirmationError, match="expired"):
            engine.execute_drill(
                BattleDrillId.EMERGENCY_ZEROIZE,
                confirm=True,
                confirm_token=challenge.confirm_token,
                confirm_phrase=ZEROIZE_CONFIRM_PHRASE,
            )
        # Zero commands must have been transmitted during all rejected attempts!
        assert len(transport.sent_commands) == sent_before_zeroize
        assert engine.zeroized is False

        # Valid two-step confirmation succeeds and signs emergency_zeroize with admin key!
        fresh_challenge = engine.request_zeroize_challenge()
        zero_report = engine.execute_drill(
            BattleDrillId.EMERGENCY_ZEROIZE,
            confirm=True,
            confirm_token=fresh_challenge.confirm_token,
            confirm_phrase=ZEROIZE_CONFIRM_PHRASE,
        )
        assert zero_report.zeroized is True
        assert engine.zeroized is True
        assert transport.state["zeroized"] is True

        zero_cmds = transport.sent_commands[sent_before_zeroize:]
        assert [c["cmd"] for c in zero_cmds] == ["emcon_set", "emergency_zeroize"]
        z_cmd = zero_cmds[1]
        assert z_cmd["actor"] == "sec-admin"
        assert z_cmd["confirm"] is True
        assert z_cmd["hmac"] == compute_oam_hmac(
            cred_by_actor["sec-admin"].secret, "emergency_zeroize", z_cmd["timestamp_ms"]
        )

        # Replay of consumed challenge token must fail closed.
        with pytest.raises(ZeroizeConfirmationError):
            engine.execute_drill(
                BattleDrillId.EMERGENCY_ZEROIZE,
                confirm=True,
                confirm_token=fresh_challenge.confirm_token,
                confirm_phrase=ZEROIZE_CONFIRM_PHRASE,
            )

    def test_mob_ops_002_tak_cot_xml_validation_and_real_udp_delivery(self) -> None:
        state = CommsOverlayState(
            node_id="tactical-bubble-01",
            callsign="SHADOW-6",
            lat=34.1381,
            lon=-116.0542,
            hae_m=612.0,
            pace_tier="A",
            bubble_health="AMBER",
            battle_drill="fob_overwatch",
            rf_radius_m=1800.0,
            active_ues=5,
            active_slot="slot_b",
            jammed_prb_ratio=0.25,
        )
        status_xml = build_comms_status_cot(state)
        root = ET.fromstring(status_xml)
        assert root.tag == "event"
        assert root.attrib["version"] == "2.0"
        assert root.attrib["uid"] == "OCUDU-5G-tactical-bubble-01"
        point = root.find("point")
        assert point is not None and point.attrib["lat"] == "34.138100"
        overlay = root.find("detail/comms_overlay")
        assert overlay is not None
        assert overlay.attrib["pace_tier"] == "A"
        assert overlay.attrib["bubble_health"] == "AMBER"
        assert overlay.attrib["battle_drill"] == "fob_overwatch"
        assert overlay.attrib["active_slot"] == "slot_b"
        ellipse = root.find("detail/shape/ellipse")
        assert ellipse is not None and ellipse.attrib["major"] == "1800.0"

        # Validate EW alert CoT and Watchdog alarm CoT XML schemas as well.
        ew_root = ET.fromstring(
            build_ew_alert_cot(
                node_id="tactical-bubble-01",
                callsign="SHADOW-6",
                lat=34.1381,
                lon=-116.0542,
                bearing_deg=245.5,
                jammed_prb_ratio=0.48,
            )
        )
        assert ew_root.attrib["version"] == "2.0"
        assert ew_root.find("detail/ew_alert").attrib["bearing_deg"] == "245.5"

        wd_root = ET.fromstring(
            build_watchdog_alarm_cot(
                node_id="tactical-bubble-01",
                callsign="SHADOW-6",
                lat=34.1381,
                lon=-116.0542,
                active_slot="slot_a",
                alarm_type="AB_AUTOMATIC_ROLLBACK",
                detail_msg="Rolled back from slot_b",
            )
        )
        assert wd_root.attrib["version"] == "2.0"
        assert wd_root.find("detail/watchdog_alarm").attrib["alarm_type"] == "AB_AUTOMATIC_ROLLBACK"

        # Real localhost UDP socket delivery test!
        received_packets: list[bytes] = []
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as rx_sock:
            rx_sock.bind(("127.0.0.1", 0))
            rx_port = rx_sock.getsockname()[1]
            rx_sock.settimeout(3.0)

            def _recv_one() -> None:
                data, _ = rx_sock.recvfrom(65535)
                received_packets.append(data)

            t = threading.Thread(target=_recv_one, daemon=True)
            t.start()

            emitter = TakCotEmitter(host="127.0.0.1", port=rx_port, protocol="udp")
            assert emitter.emit(status_xml) is True
            t.join(timeout=3.0)

        assert len(received_packets) == 1
        delivered_root = ET.fromstring(received_packets[0].decode("utf-8"))
        assert delivered_root.attrib["uid"] == "OCUDU-5G-tactical-bubble-01"
        assert emitter.tx_count == 1

        # Also verify real localhost TCP CoT delivery (matching tak-server:8087 TCP).
        tcp_received: list[bytes] = []
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            srv_port = srv.getsockname()[1]
            srv.settimeout(3.0)

            def _accept_one() -> None:
                conn, _ = srv.accept()
                with conn:
                    tcp_received.append(conn.recv(65535))

            t_tcp = threading.Thread(target=_accept_one, daemon=True)
            t_tcp.start()

            tcp_emitter = TakCotEmitter(host="127.0.0.1", port=srv_port, protocol="tcp")
            assert tcp_emitter.emit(status_xml) is True
            t_tcp.join(timeout=3.0)

        assert len(tcp_received) == 1
        assert ET.fromstring(tcp_received[0].decode("utf-8").strip()).attrib["version"] == "2.0"

    def test_mob_ops_002_http_c2_server_end_to_end(self, tmp_path: Path) -> None:
        creds = _default_credentials()
        signer = OAMCommandSigner(creds)
        transport = MockOAMTransport(credentials=creds)
        client = OcuduOamClient(signer=signer, transport=transport)
        engine = BattleDrillEngine(client)
        ab_mgr = ABRecoveryManager(tmp_path / "ab_state.json")

        # Bind a real localhost UDP listener to verify live CoT emission from C2 server.
        udp_rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp_rx.bind(("127.0.0.1", 0))
        udp_rx.settimeout(3.0)
        rx_port = udp_rx.getsockname()[1]

        tak_emitter = TakCotEmitter(host="127.0.0.1", port=rx_port, protocol="udp")
        app = SoldierC2App(
            drill_engine=engine,
            ab_manager=ab_mgr,
            tak_emitter=tak_emitter,
            node_ctx=NodeContext(node_id="c2-node-01", callsign="VIPER-1"),
            emit_cot_on_drill=True,
        )
        server = SoldierC2Server(app, host="127.0.0.1", port=0)
        server.start_background()
        try:
            base = server.base_url

            # 1. GET / serves dark NVG HTML UI with zero external CDN dependencies.
            code, ctype, raw_html = _http_request(f"{base}/")
            assert code == 200
            assert "text/html" in ctype
            html = raw_html.decode("utf-8")
            assert "SOLDIER C2 CONSOLE" in html
            assert "https://" not in html and "http://" not in html

            # 2. GET /api/status
            code, _, body = _http_request(f"{base}/api/status")
            assert code == 200
            st = json.loads(body.decode("utf-8"))
            assert st["node_id"] == "c2-node-01"
            assert st["active_drill"] == "convoy_otm"
            assert st["pace_tier"] == "P"

            # 3. POST /api/drill -> emcon_silent_approach updates state and emits UDP CoT
            code, _, body = _http_request(
                f"{base}/api/drill", method="POST", json_body={"drill": "emcon_silent_approach"}
            )
            assert code == 200
            resp = json.loads(body.decode("utf-8"))
            assert resp["report"]["drill_id"] == "emcon_silent_approach"
            assert resp["node_status"]["pace_tier"] == "E"
            assert resp["node_status"]["bubble_health"] == "AMBER"

            udp_pkt, _ = udp_rx.recvfrom(65535)
            cot_root = ET.fromstring(udp_pkt.decode("utf-8"))
            assert cot_root.find("detail/comms_overlay").attrib["battle_drill"] == "emcon_silent_approach"

            # 4. POST /api/drill refuses emergency_zeroize (403)
            code, _, _ = _http_request(
                f"{base}/api/drill", method="POST", json_body={"drill": "emergency_zeroize"}
            )
            assert code == 403

            # 5. GET /api/cot returns valid XML
            code, ctype, xml_bytes = _http_request(f"{base}/api/cot")
            assert code == 200
            assert "xml" in ctype
            assert ET.fromstring(xml_bytes.decode("utf-8")).attrib["version"] == "2.0"

            # 6. POST /api/zeroize enforces two-step confirmation end-to-end
            code, _, _ = _http_request(
                f"{base}/api/zeroize",
                method="POST",
                json_body={"step": "confirm", "confirm": True, "confirm_token": "bogus"},
            )
            assert code == 403

            code, _, chal_body = _http_request(
                f"{base}/api/zeroize", method="POST", json_body={"step": "challenge"}
            )
            assert code == 200
            token = json.loads(chal_body.decode("utf-8"))["challenge"]["confirm_token"]

            code, _, z_body = _http_request(
                f"{base}/api/zeroize",
                method="POST",
                json_body={
                    "step": "confirm",
                    "confirm": True,
                    "confirm_token": token,
                    "confirm_phrase": ZEROIZE_CONFIRM_PHRASE,
                },
            )
            assert code == 200
            z_data = json.loads(z_body.decode("utf-8"))
            assert z_data["status"] == "zeroized"
            assert z_data["node_status"]["zeroized"] is True
            # Drain CoT emitted on zeroize
            zeroize_pkt, _ = udp_rx.recvfrom(65535)
            assert ET.fromstring(zeroize_pkt.decode("utf-8")).find("detail/comms_overlay").attrib["bubble_health"] == "RED"

            # 7. POST /api/recovery/probe drives A/B rollback & emits watchdog alarm CoT
            ab_mgr.stage_update("2.0.0-bad-http")
            ab_mgr.on_boot()
            for _ in range(3):
                p_code, _, p_body = _http_request(
                    f"{base}/api/recovery/probe",
                    method="POST",
                    json_body={
                        "healthy": False,
                        "detail": "odu crash",
                        "subsystems": {"ocucp": True, "ocuup": True, "odu": False, "pace": True, "mesh": True},
                    },
                )
                assert p_code == 200
            last_probe = json.loads(p_body.decode("utf-8"))
            assert last_probe["decision"]["rollback_triggered"] is True
            assert last_probe["ab_recovery"]["active_slot"] == "slot_a"
            wd_pkt, _ = udp_rx.recvfrom(65535)
            assert ET.fromstring(wd_pkt.decode("utf-8")).find("detail/watchdog_alarm").attrib["alarm_type"] == "AB_AUTOMATIC_ROLLBACK"
        finally:
            server.stop()
            udp_rx.close()


# =============================================================================
# MOB-OPS-003: Immutable A/B Rollback & Autonomous Watchdog Recovery Manager
# =============================================================================


class TestMobOps003ImmutableABRecovery:
    """Tests for MOB-OPS-003: A/B staging, healthy commit, crash/watchdog rollback, audit logs."""

    def test_mob_ops_003_stage_healthy_boot_and_commit_with_subsystem_gating(
        self, tmp_path: Path
    ) -> None:
        state_file = tmp_path / "ab_boot_state.json"
        mgr = ABRecoveryManager(
            state_file,
            max_failed_boots=3,
            healthy_probes_required=3,
            initial_version="1.0.0-good",
        )
        assert mgr.state.active_slot == "slot_a"
        assert mgr.state.committed is True
        assert mgr.state.last_good_slot == "slot_a"

        # Stage update into slot_b.
        mgr.stage_update("2.0.0-rc1", image_sha256="abc123")
        assert mgr.state.active_slot == "slot_b"
        assert mgr.state.standby_slot == "slot_a"
        assert mgr.state.last_good_slot == "slot_a"
        assert mgr.state.committed is False

        # Reload from disk to verify atomic persistence.
        mgr = ABRecoveryManager(state_file)
        boot_dec = mgr.on_boot()
        assert boot_dec.action == "continue"
        assert boot_dec.boot_attempts == 1
        assert boot_dec.rollback_triggered is False

        all_ok = {"ocucp": True, "ocuup": True, "odu": True, "pace": True, "mesh": True}
        # Probe 1 & 2 healthy -> not yet committed.
        d1 = mgr.record_health_check(True, "probe 1", subsystems=all_ok)
        d2 = mgr.record_health_check(True, "probe 2", subsystems=all_ok)
        assert d1.committed is False and d2.committed is False

        # Single degraded subsystem (odu=False) resets healthy streak fail-closed!
        degraded = dict(all_ok, odu=False)
        d_bad = mgr.record_health_check(True, "odu stalled", subsystems=degraded)
        assert d_bad.committed is False
        assert mgr.state.consecutive_healthy_probes == 0

        # 3 consecutive healthy probes commit slot_b as the new last_good_slot.
        mgr.record_health_check(True, "p1", subsystems=all_ok)
        mgr.record_health_check(True, "p2", subsystems=all_ok)
        d_commit = mgr.record_health_check(True, "p3", subsystems=all_ok)
        assert d_commit.action == "commit"
        assert d_commit.committed is True
        assert d_commit.active_slot == "slot_b"
        assert d_commit.last_good_slot == "slot_b"
        assert d_commit.boot_attempts == 0

    def test_mob_ops_003_automatic_rollback_on_repeated_boot_crashes(
        self, tmp_path: Path
    ) -> None:
        state_file = tmp_path / "ab_crash_state.json"
        mgr = ABRecoveryManager(state_file, max_failed_boots=3, initial_version="1.0.0-stable")
        mgr.stage_update("2.1.0-broken")
        assert mgr.state.active_slot == "slot_b"

        # Simulate 3 hard crashes/brownouts during boot without committing.
        for expected_attempt in (1, 2, 3):
            mgr = ABRecoveryManager(state_file)
            dec = mgr.on_boot()
            assert dec.action == "continue"
            assert dec.boot_attempts == expected_attempt
            assert dec.active_slot == "slot_b"
            assert dec.rollback_triggered is False

        # Next boot detects failed attempts reached max_failed_boots -> deterministic rollback!
        mgr = ABRecoveryManager(state_file)
        rb_dec = mgr.on_boot()
        assert rb_dec.action == "rollback"
        assert rb_dec.rollback_triggered is True
        assert rb_dec.active_slot == "slot_a"
        assert rb_dec.last_good_slot == "slot_a"
        assert rb_dec.committed is True
        assert mgr.state.rollback_count == 1
        assert mgr.state.slots["slot_b"].status == "failed"
        assert mgr.state.slots["slot_a"].status == "healthy"

    def test_mob_ops_003_automatic_rollback_on_watchdog_probe_failures_and_audit_log(
        self, tmp_path: Path
    ) -> None:
        state_file = tmp_path / "ab_watchdog_state.json"
        audit_file = tmp_path / "ab_watchdog_audit.jsonl"
        mgr = ABRecoveryManager(
            state_file,
            audit_log_path=audit_file,
            max_failed_boots=3,
            initial_version="1.0.0-stable",
        )
        mgr.stage_update("2.2.0-bad-du")
        mgr.on_boot()

        bad_subsystems = {"ocucp": True, "ocuup": True, "odu": False, "pace": True, "mesh": True}
        d1 = mgr.record_health_check(False, "odu late_tx critical", subsystems=bad_subsystems)
        d2 = mgr.record_health_check(False, "odu late_tx critical", subsystems=bad_subsystems)
        assert d1.rollback_triggered is False and d2.rollback_triggered is False

        # 3rd consecutive unhealthy watchdog probe triggers immediate deterministic rollback.
        d3 = mgr.record_health_check(False, "odu late_tx critical", subsystems=bad_subsystems)
        assert d3.action == "rollback"
        assert d3.rollback_triggered is True
        assert d3.active_slot == "slot_a"
        assert d3.committed is True
        assert mgr.state.rollback_count == 1

        # Verify structured JSONL audit log persisted cleanly with complete events.
        lines = [json.loads(line) for line in audit_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        events = [rec["event"] for rec in lines]
        assert "ab_state_initialized" in events
        assert "slot_update_staged" in events
        assert "slot_boot_trial" in events
        assert "watchdog_probe_unhealthy" in events
        assert "automatic_rollback" in events
        rb_record = next(rec for rec in lines if rec["event"] == "automatic_rollback")
        assert rb_record["failed_slot"] == "slot_b"
        assert rb_record["rollback_target"] == "slot_a"
        assert rb_record["rollback_count"] == 1

        # Verify CLI commands work cleanly against the persisted state file.
        assert ab_cli.main(["--state-file", str(state_file), "status"]) == 0
        assert ab_cli.main(["--state-file", str(state_file), "stage", "--version", "2.3.0-fixed"]) == 0
        assert ab_cli.main(["--state-file", str(state_file), "boot"]) == 0
        assert ab_cli.main(["--state-file", str(state_file), "probe", "--healthy", "true"]) == 0
