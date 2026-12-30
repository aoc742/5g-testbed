# OCUDU Defense-Ready 5G RAN — Workspace Documentation Hub

This folder contains the complete engineering, operational, verification, and Program-of-Record readiness documentation for the defense-hardened OCUDU 5G NR RAN implemented on branch `feat/defense-ready` in `src/ocudu` (`git@github.com:aoc742/ocudu.git`).

---

## 1. Executive Briefing & Master References

| Document | Audience | Purpose |
| :--- | :--- | :--- |
| [OCUDU_Defense_Ready_5G_RAN_Overview.pptx](OCUDU_Defense_Ready_5G_RAN_Overview.pptx) | Leadership, Systems Engineers, Customers | 12-slide widescreen technical briefing with 300-DPI architecture, RF/EW, PNT, DDIL, spectrum, and verification diagrams |
| [OCUDU_Defense_Ready_5G_RAN_Overview.pdf](OCUDU_Defense_Ready_5G_RAN_Overview.pdf) | All Stakeholders | Print/distribution PDF export of the 12-slide briefing deck |
| [TESTING_AND_VERIFICATION_GUIDE.md](TESTING_AND_VERIFICATION_GUIDE.md) | Test Engineers, Operators, Integrators | Step-by-step commands to build, unit-test, `--dryrun` validate, live-E2E verify, and invoke all 12 runtime C2 commands for every defense requirement |
| [REQUIREMENTS_TRACEABILITY.md](REQUIREMENTS_TRACEABILITY.md) | Systems Engineering, QA, Auditors | Master Requirements Traceability Matrix (RTM) mapping all 23 `DEF-*` requirements to branches, source files, GoogleTest cases, and verification status |
| [YAML_FEATURE_TOGGLES.md](../mobile-ops/YAML_FEATURE_TOGGLES.md) | Operators, Integrators, Test Engineers | Complete per-feature YAML enable/disable reference covering all 23 `DEF-*` and 15 `MOB-*` features (defaults, keys, copy-paste configs) |
| [OCUDU_Mobile_Defense_OV1.png](../mobile-ops/OCUDU_Mobile_Defense_OV1.png) / [PDF](../mobile-ops/OCUDU_Mobile_Defense_OV1.pdf) | Leadership, Systems Engineers, Operators | DoDAF OV-1 High-Level Operational Concept Graphic unifying all 38 Defense (`DEF-*`) and Mobile Ops (`MOB-*`) capabilities in one mission view |
| [MISSION_READINESS_NON_SOFTWARE_CHECKLIST.md](MISSION_READINESS_NON_SOFTWARE_CHECKLIST.md) | Program Managers, ISSOs, Hardware Leads | Actionable TRL 9 / Program-of-Record checklist of non-software & human-in-the-loop prerequisites (CMVP/CSfC, RMF/ATO, MIL-STD, OTA EW range, DD 1494, SCRM/SEP, CONOPS) |

---

## 2. Workstream Technical Guides

Each defense workstream was developed on an isolated feature branch off `feat/iab-rel18` and integrated cleanly into `feat/defense-ready`:

| Workstream | OCUDU Branch | Requirements | Technical & Operator Guide |
| :--- | :--- | :--- | :--- |
| **WS1: Cryptographic Compliance, Zeroization, OFH MACsec & CSfC** | `feat/defense-crypto-zeroize` | `DEF-SEC-001` .. `DEF-SEC-004` | [01_crypto_zeroize_ofh_csfc.md](01_crypto_zeroize_ofh_csfc.md) |
| **WS2: EW Resilience — Instant EMCON, LPI/LPD & Stealth Power** | `feat/defense-ew-emcon-lpi` | `DEF-EW-001` .. `DEF-EW-004` | [02_ew_emcon_lpi_stealth.md](02_ew_emcon_lpi_stealth.md) |
| **WS3: EW Anti-Jam, Dynamic PRB Notching & Escape Agility** | `feat/defense-ew-antijam` | `DEF-AJ-001` .. `DEF-AJ-004` | [03_ew_antijam_prb_notching.md](03_ew_antijam_prb_notching.md) |
| **WS4: GNSS-Denied PNT Holdover & Anti-Spoofing** | `feat/defense-gnss-holdover` | `DEF-PNT-001` .. `DEF-PNT-004` | [04_gnss_denied_pnt_holdover.md](04_gnss_denied_pnt_holdover.md) |
| **WS5: DDIL Survivability, SATCOM, Mission QoS & UL-Heavy ISR TDD** | `feat/defense-ddil-mission-qos` | `DEF-DDIL-001` .. `DEF-DDIL-004` | [05_ddil_iops_mission_qos.md](05_ddil_iops_mission_qos.md) |
| **WS6: Tactical Non-3GPP Spectrum, Hardened OAM & Watchdog** | `feat/defense-tactical-oam-spectrum` | `DEF-SPEC-001`, `DEF-OAM-001` .. `DEF-OAM-002` | [06_tactical_spectrum_oam_watchdog.md](06_tactical_spectrum_oam_watchdog.md) |

---

## 3. Quick-Start Verification from Workspace Root

Ensure `src/ocudu` is checked out on `feat/defense-ready` and the Docker Compose stack is running (`make up`):

```bash
# Run automated RTM audit + all 14 defense unit test binaries + 3 turnkey YAML --dryrun checks
make verify-defense-fast

# Run full defense verification including live 5G SA E2E attach, ICMP ping, PCAP audit, and key-redaction check
make verify-defense
```

See [TESTING_AND_VERIFICATION_GUIDE.md](TESTING_AND_VERIFICATION_GUIDE.md) for per-feature verification commands, live WebSocket JSON test sequences, and expected outputs.
