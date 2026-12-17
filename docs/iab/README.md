# OCUDU + Duranta 3GPP Rel-16 / Rel-17 / Rel-18 IAB & Mobile IAB Documentation

This directory is the **single source of truth** for the commercial-grade 3GPP Integrated Access and Backhaul (IAB) and Rel-18 Mobile IAB (`mIAB`) implementation spanning:

- **Workspace Repository (`.`):** Branch `feat/iab-workspace` — Docker topologies, Multi-Node ZMQ Virtual RF Broker, master 3GPP traceability database, PCAP conformance scripts, and cross-repo docs.
- **OCUDU (`src/ocudu`):** Branch `feat/iab-rel18` — IAB-donor-CU-CP (`ocucp`), IAB-donor-CU-UP (`ocuup`), IAB-donor-DU / IAB-DU / mIAB-DU (`odu`), `lib/bap`, dynamic topology & routing engine, XnAP inter-donor migration, NR-DC SCG orchestration, and H/S/NA scheduler.
- **Duranta 5G NR UE (`src/openairinterface5g`):** Branch `feat/iab-mt-rel18` — Rel-18.8.0 NR RRC ASN.1, IAB-MT / mIAB-MT RRC & NAS, `nr_bap` sublayer, 16-bit BH-RLC channels, 2-octet eLCID & IAB MAC CEs, NR-DC dual-parent MCG+SCG, and OTA `T_delta` / H-S-NA / DCI 2_5 PHY.

## Key Documents

- **[EXECUTIVE_OVERVIEW_AND_VERIFICATION_GUIDE.md](EXECUTIVE_OVERVIEW_AND_VERIFICATION_GUIDE.md)** — Manager-ready executive summary, visual architecture diagrams (`images/*.svg` + Mermaid), feature justification catalog, and step-by-step manual human verification guide (one feature at a time).
- [IAB_IMPLEMENTATION_PLAN.md](IAB_IMPLEMENTATION_PLAN.md) — Complete 10-phase (Phases 0–9) master implementation roadmap & locked architectural decisions.
- [requirements.yaml](requirements.yaml) — Machine-checked registry of all 3GPP requirements (`REQ-IAB-*`).
- [spec_traceability_matrix.md](spec_traceability_matrix.md) — Auto-generated 3GPP TS Clause → Code → Test traceability matrix (regenerated via `python3 scripts/verify_traceability.py --generate`).
- [verification/test_plan_matrix.md](verification/test_plan_matrix.md) — Auto-generated verification matrix per phase and test tier.
- [verification/conformance_checklists/](verification/conformance_checklists/) — Human-auditable sign-off checklists per phase.

## Traceability & Verification Workflow

Every code change must follow the atomic commit & verification discipline:

1. Implement one logical feature + its GTest unit test(s) on the appropriate feature branch (never `main` or `develop`).
2. Update `docs/iab/requirements.yaml` with exact `code_refs`, `unit_tests`, `integration_tests`, and updated `status` (`PLANNED` → `IN_PROGRESS` → `IMPLEMENTED` → `VERIFIED`).
3. Regenerate and validate the traceability matrices:
   ```bash
   python3 scripts/verify_traceability.py --generate
   python3 scripts/verify_traceability.py --check
   ```
4. Verify PCAP conformance after ZMQ/OTA runs:
   ```bash
   python3 scripts/verify_iab_pcap.py --profile <phase-profile> --pcap-dir ./pcaps
   ```
5. Commit using the mandatory 3GPP trailer format:
   ```text
   <scope>(<repo>): <concise imperative summary>

   <Technical explanation.>

   3GPP-Spec: TS 38.340 §6.2.2
   Req-ID: REQ-IAB-BAP-001
   Verified-By: bap_pdu_test
   ```
