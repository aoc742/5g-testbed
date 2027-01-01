"""Live ephemeral HTTP server tests for CND-ICI REST & HMAC peer negotiation API."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from services.network_deconfliction.actuators import InMemoryMockActuator
from services.network_deconfliction.cli import main as cli_main
from services.network_deconfliction.models import (
    CellConfig,
    DeconflictionConfig,
    DeconflictionTier,
    DetectorConfig,
    MitigationConfig,
    PeerCoordinationConfig,
    PeerState,
    ServerConfig,
)
from services.network_deconfliction.orchestrator import DeconflictionOrchestrator
from services.network_deconfliction.peer_protocol import PeerHttpClient, PeerMessageSigner
from services.network_deconfliction.server import DeconflictionHttpServer


def _http_json(
    url: str,
    *,
    method: str = "GET",
    body: dict | None = None,
) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def test_rest_endpoints_override_audit_and_hmac_peer_negotiation() -> None:
    """Ephemeral ThreadingHTTPServer serves /healthz, /status, /telemetry, /audit, /override, and HMAC /peer/negotiate."""
    secret = "test-shared-peer-secret-123"
    cfg_a = DeconflictionConfig(
        network_id="network-a",
        mission_priority=100,
        cell=CellConfig(gnb_id=411, pci=1, dl_arfcn=632628, nof_prbs=51),
        peer_coordination=PeerCoordinationConfig(enabled=True, shared_secret=secret, num_networks=2),
        detector=DetectorConfig(ewma_alpha=1.0, onset_dwell_s=0.0, clear_dwell_s=0.0),
        mitigation=MitigationConfig(cooldown_s=0.0),
        server=ServerConfig(host="127.0.0.1", port=0),
    )
    mock_a = InMemoryMockActuator()
    orch_a = DeconflictionOrchestrator(cfg_a, mock_a)
    server_a = DeconflictionHttpServer(orch_a, host="127.0.0.1", port=0)
    server_a.start()

    try:
        base = server_a.base_url

        # 1. GET /healthz
        code, health = _http_json(f"{base}/healthz")
        assert code == 200
        assert health["status"] == "ok"
        assert health["network_id"] == "network-a"
        assert health["active_tier"] == "TIER_0_NOMINAL"

        # 2. GET /api/v1/status & /api/v1/telemetry
        code, status = _http_json(f"{base}/api/v1/status")
        assert code == 200
        assert status["network_id"] == "network-a"

        code, tel = _http_json(f"{base}/api/v1/telemetry")
        assert code == 200
        assert tel["network_id"] == "network-a"

        # 2b. POST /api/v1/telemetry so network-a reports 2 active UEs (higher than peer_b's 1 UE)
        code, st_after_tel = _http_json(
            f"{base}/api/v1/telemetry",
            method="POST",
            body={
                "telemetry": {
                    "dl_bler": 0.01,
                    "ul_bler": 0.01,
                    "pusch_snr_db": 22.0,
                    "dl_cqi": 14.0,
                    "active_ue_count": 2,
                },
                "neighbors": [],
            },
        )
        assert code == 200
        assert st_after_tel["latest_telemetry"]["active_ue_count"] == 2

        # 3. POST /api/v1/peer/negotiate with valid HMAC via PeerHttpClient
        client_signer = PeerMessageSigner(shared_secret=secret)
        peer_client = PeerHttpClient(signer=client_signer, timeout_s=3.0)
        peer_b_state = PeerState(
            network_id="network-b",
            gnb_id=412,
            pci=2,
            dl_arfcn=632628,
            nof_prbs=51,
            mission_priority=100,
            active_ue_count=1,
        )
        remote_resp = peer_client.negotiate(base, peer_b_state)
        assert remote_resp is not None
        assert remote_resp.network_id == "network-a"
        assert remote_resp.gnb_id == 411

        # 4. POST /api/v1/peer/negotiate with tampered HMAC -> 401
        bad_envelope = client_signer.sign(peer_b_state.to_dict())
        bad_envelope["payload"]["pci"] = 999
        code, err = _http_json(f"{base}/api/v1/peer/negotiate", method="POST", body=bad_envelope)
        assert code == 401
        assert err["reason"] == "invalid_hmac"

        # 5. POST /api/v1/peer/negotiate replay -> 401
        good_envelope = client_signer.sign(peer_b_state.to_dict())
        code1, _ = _http_json(f"{base}/api/v1/peer/negotiate", method="POST", body=good_envelope)
        assert code1 == 200
        code2, err2 = _http_json(f"{base}/api/v1/peer/negotiate", method="POST", body=good_envelope)
        assert code2 == 401
        assert err2["reason"] == "replay_detected"

        # 6. POST /api/v1/override -> force TIER_2_ORTHOGONAL_ICIC
        code, ov = _http_json(
            f"{base}/api/v1/override",
            method="POST",
            body={"tier": "TIER_2_ORTHOGONAL_ICIC", "reason": "drill_test", "operator": "ops-1"},
        )
        assert code == 200
        assert ov["override_active"] is True
        assert ov["status"]["active_tier"] == "TIER_2_ORTHOGONAL_ICIC"
        assert mock_a.dl_masked_prbs == list(range(26, 51))  # Primary partition 0 masks [26..50]

        # Invalid override tier -> 400
        code, _ = _http_json(f"{base}/api/v1/override", method="POST", body={"tier": "INVALID_TIER"})
        assert code == 400

        # 7. GET /api/v1/audit contains the override record
        code, audit = _http_json(f"{base}/api/v1/audit")
        assert code == 200
        assert audit["count"] >= 1
        assert audit["events"][-1]["to_tier"] == "TIER_2_ORTHOGONAL_ICIC"
        assert audit["events"][-1]["is_override"] is True

        # 8. DELETE /api/v1/override clears override
        code, clr = _http_json(f"{base}/api/v1/override", method="DELETE")
        assert code == 200
        assert clr["cleared"] is True
        assert clr["was_override_active"] is True
        assert clr["status"]["override_active"] is False

        # 9. Verify CLI validate subcommand exits 0 on shipped YAML
        assert cli_main(["validate", "--config", "configs/deconfliction/network_a.yml"]) == 0
    finally:
        server_a.stop()
