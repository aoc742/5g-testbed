# Defense Mission-Readiness Checklist: Non-Software & Human-in-the-Loop Prerequisites (TRL 6 -> TRL 9)

The `feat/defense-ready` branch of OCUDU implements and verifies all software-solvable defense RAN controls (`DEF-SEC`, `DEF-EW`, `DEF-AJ`, `DEF-PNT`, `DEF-DDIL`, `DEF-SPEC`, `DEF-OAM`). Achieving full **Program of Record (TRL 9)** mission deployment additionally requires the following seven categories of hardware, laboratory certification, legal/regulatory, and human operational completion.

---

## 1. Accredited Cryptographic & COMSEC Certification

| Gate Item | Software Baseline Already Built | Required Human / Lab / Government Action | Owner(s) |
| :--- | :--- | :--- | :--- |
| **FIPS 140-3 CMVP Module** | `defense_crypto_policy` enforces AES-only (`NEA2`/`NIA2`), ZUC lockout, and `mbedtls_platform_zeroize`. | Bind crypto backends to a **NIST CMVP-validated FIPS 140-3 cryptographic module** (or hardware HSM / TPM 2.0) and complete accredited lab validation. | Crypto Eng / Accredited Lab |
| **NSA CSfC / Type-1 COMSEC** | CSfC UDP MTU clamping, DSCP preservation, DTLS 1.2+/CNSA checks, AES-256-GCM OFH MACsec & NETLINK_XFRM. | Procure and integrate **NSA CSfC-listed dual-layer IPsec/MACsec** components or **Type-1 HAIPE** inline encryptors for classified backhaul/midhaul/fronthaul transport. | COMSEC Eng / NSA CSfC Integrator |
| **PKI / KMI / Physical Zeroize** | Software `emergency_zeroize_registry` and confirmed `emergency_zeroize` OAM command. | Establish **EKMS/KMI** key-fill procedures, defense CA/PKI enrollment, certificate revocation workflows, and wire physical chassis tamper/zeroize switches to trigger `emergency_zeroize`. | ISSO / Hardware Eng |

---

## 2. Government Cybersecurity Accreditation (RMF / ATO)

| Gate Item | Software Baseline Already Built | Required Human / Government Action | Owner(s) |
| :--- | :--- | :--- | :--- |
| **STIG & Iron Bank Packaging** | MbedTLS HMAC-SHA256 OAM auth, fail-closed RBAC, rate limiting, redacted JSON audit stream, OSS-Fuzz. | Build hardened OS/kernel images meeting **DISA STIG** baselines; package `ocucp`/`ocuup`/`odu` through **DoD Platform One / Iron Bank** with signed SBOMs and continuous CVE scanning. | DevSecOps / Platform Team |
| **RMF Controls & Independent CVPA** | Traceable security controls in `REQUIREMENTS_TRACEABILITY.md`. | Author full **NIST SP 800-53 / RMF** body of evidence; execute independent **Red Team / Cooperative Vulnerability & Penetration Assessment (CVPA)** on the integrated appliance. | ISSO / SCA / Red Team |
| **Authority to Operate (ATO)** | Clean `-Wall -Werror` build & verified security tests. | Obtain formal **Authorizing Official (AO)** ATO approval for target NIPR/SIPR/tactical enclave. | Authorizing Official |

---

## 3. Ruggedized Hardware Integration, SWaP-C & MIL-STD Qualification

| Gate Item | Software Baseline Already Built | Required Human / Hardware Action | Owner(s) |
| :--- | :--- | :--- | :--- |
| **Low-SWaP Edge Compute** | Validated on x86 Docker + ZMQ virtual RF with DPDK BBDEV HAL hooks. | Port, tune, and soak-test real-time L1/L2 on target ruggedized compute (**SOSA/CMOSS VPX blades**, conduction-cooled ARM64/FPGA/edge-GPU) within vehicular/UAV/man-pack power & thermal limits (<50-150 W). | Embedded / Hardware Eng |
| **Physical PNT & RF Hardware** | `timing_sync_supervisor`, `rf_frontend_blanking_controller`, tactical band presets (501-504). | Integrate physical **CSAC/OCXO** oscillators, **anti-jam CRPA GNSS antennas**, hardware RF TX/RX blanking switches, and rugged tactical O-RUs/SDRs with PAs/filters covering NATO Band IV and DoD S/C bands. | RF / PNT Hardware Eng |
| **Environmental & Emanations Qualification** | N/A (physical testing). | Pass certified chamber tests for **MIL-STD-810** (shock, vibe, dust, altitude, thermal), **MIL-STD-461** (EMI/EMC), and **TEMPEST** (compromised emanations where required). | Environmental Test Lab |

---

## 4. Over-the-Air (OTA) EW Range Testing & Operational Evaluation (OT&E)

| Gate Item | Software Baseline Already Built | Required Human / Range Action | Owner(s) |
| :--- | :--- | :--- | :--- |
| **Live EW Chamber & Open-Air Range** | Simulated interference spikes, ZMQ frequency retuning, and unit-tested EMCON/LPI/AJ FSMs. | Conduct live OTA trials at DoD EW ranges (e.g., YPG, Dugway, China Lake, NTC) against **real hardware narrowband/wideband jammers, live GPS spoofers/meaconers, and moving vehicles/UAVs**. | EW Test Lead / Range Ops |
| **Empirical LPI/LPD Characterization** | Configurable 160 ms SSB, 64-bit beam mask, stealth TX backoff. | Measure real-world SIGINT/DF probability of intercept against adversarial receivers and calibrate mission RF power/beam profiles. | SIGINT / EW Analysts |
| **Multi-Vendor IOT & OT&E** | Verified end-to-end with Intel Aether 5GC and Duranta 5G NR UE. | Complete formal IOT and **Operational Test & Evaluation (OT&E)** across fielded tactical UEs (Samsung TE, ruggedized Android, UAV/UGV modems), DoD cores, and legacy MANET/Link-16/RoIP gateways. | Systems Test / OT&E Team |

---

## 5. Spectrum Certification & Host-Nation Authorization

| Gate Item | Software Baseline Already Built | Required Human / Regulatory Action | Owner(s) |
| :--- | :--- | :--- | :--- |
| **DD Form 1494 / J/F-12 Certification** | One-line NATO Band IV, DoD S/C, and UHF-L presets (`DEF-SPEC-001`). | Obtain formal **NTIA / DoD DD Form 1494 (Stages 1-4)** spectrum supportability and equipment RF type approval before transmitting over the air. | Spectrum Manager |
| **Host-Nation & Theater Coordination** | Escape-channel priority table (`DEF-AJ-003`). | Coordinate host-nation spectrum allocations, clean escape frequencies, and theater **EMCON / PACE** communications plans. | J6 / Theater Spectrum Ops |

---

## 6. Supply Chain Provenance (SCRM), Legal & Classification Control

| Gate Item | Software Baseline Already Built | Required Human / Legal Action | Owner(s) |
| :--- | :--- | :--- | :--- |
| **NDAA Sec 889 / CMMC SCRM** | Open, inspectable C++ source under BSD-3-Clause; ZUC lockout in defense profiles. | Audit complete hardware + firmware + library bill of materials for **NDAA Section 889** and **CMMC** compliance (NICs, FPGAs, O-RUs, RF front-ends, oscillators). | Supply Chain / Legal |
| **3GPP SEP Patent Licensing** | Flagged in OCUDU `README.md` / `LICENSE`. | Establish commercial/government licensing or prime-contractor indemnification for **3GPP Standard Essential Patents (SEPs)**. | Legal / Contracts |
| **ITAR / EAR / SCG Controls** | Publicly-safe 3GPP/O-RAN defense software controls. | Review and apply **ITAR / EAR / Security Classification Guide (SCG)** markings to any classified EW parameters, custom anti-jam waveforms, or theater frequency plans. | Export Control / Security |

---

## 7. Warfighter CONOPS, Training & Program-of-Record Sustainment

| Gate Item | Software Baseline Already Built | Required Human / Program Action | Owner(s) |
| :--- | :--- | :--- | :--- |
| **Soldier-Proof UI & TTPs** | 12 JSON remote-control commands + TAK/SIEM audit & watchdog alarm JSON schemas. | Integrate OAM controls into push-button **ATAK / TAK / military NMS** workflows and author field **CONOPS & TTPs** (EMCON drills, anti-jam escape, PNT spoof response, capture zeroization). | Training / C2 Integrators |
| **LTS Sustainment & Cleared Support** | Modular branches, RTM verifier, CI-friendly GoogleTest suites. | Establish frozen fielded LTS baselines, **24/7 cleared L1-L3 engineering support**, hardware depot spares, and contractual CVE patching SLAs. | Sustainment Lead / Prime |
