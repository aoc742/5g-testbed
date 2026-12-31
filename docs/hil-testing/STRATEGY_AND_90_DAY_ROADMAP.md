# Open-Core Strategy, Business Model & 90-Day Execution Roadmap

> **Strategic Ambition:** Make your company the **authoritative, neutral standard-setter** for OCUDU hardware and outdoor 5G verification—the **"UL / Wi-Fi Alliance / Phoronix Test Suite"** of the open-source 5G RAN industry.

---

## 1. Strategic Positioning: Why Open-Core Wins Here

In open-source telecom, companies that hoard proprietary test scripts fail to build ecosystem gravity, while companies that give away *everything* fail to capture value. The winning playbook is **Open Standard + Open Core Harness + Commercial Certification, Enterprise/Defense Packs & Turnkey Hardware**:

### What We Give Away Open-Source (Apache-2.0 — Maximum Ecosystem Gravity)
1. **`O5G-RFC v0.1` Specification:** Open normative test definitions (`RFC-L1..L4`), 3GPP/O-RAN threshold tables, and JSON scorecard schemas so OEMs, integrators, and DoD RFPs cite **our test IDs** (`"Must pass O5G-L1-RF and O5G-L3-OTA"`).
2. **`ocudu-verify` Core Runner & Probes (`ran-probe`, `ue-probe`):** Free CLI + ZMQ adapter + basic USRP/Quectel drivers + Parquet correlator so every OCUDU developer and university lab adopts our format on Day 1.
3. **Public OCUDU Radio Compatibility Leaderboard:** Free, transparent web portal showcasing certified SDRs and O-RUs alongside their reproducible **Golden OCUDU YAML Configs**.
4. **Open Reference Rig BOMs:** Published schematics and parts lists (`Rig A` & `Rig B`) so anyone can replicate the hardware setup.

### What We Monetize (4 High-Margin Commercial Engines)

| Revenue Engine | Target Buyer | Offering | Typical Price / Model |
| :--- | :--- | :--- | :--- |
| **1. "OCUDU Field-Verified™" OEM Certification Lab** | SDR & O-RU Vendors (Ettus/NI, Epiq, Benetel, Foxconn, Lite-On, Pegatron, Airspan, defense radio OEMs) | Independent `L1-RF` / `L2-CH` / `L3-OTA` lab testing, signed Evidence Bundle, public leaderboard listing, Golden Config publishing, and annual OCUDU release re-certification. | `$15k – $45k` per radio model + `$10k/yr` continuous release re-cert |
| **2. Commercial `ocudu-verify` Pro & Defense Packs** | Defense Primes, System Integrators, Private 5G Operators, Telecom Labs | Licensed `L2-CH` / `L4-TAC` EW jamming/spoofing suites, multi-vendor O-RU M-Plane fleet drivers, automated TAK/NTPF 3D mission replay, CI/CD Sim-to-Real regression dashboard, and DoD ATO/T&E compliance report templates. | `$25k – $150k/yr` enterprise / site license |
| **3. Turnkey "Drive-Test & HIL Rig-in-a-Box"** | DoD T&E Units, Integrators, Carriers, Field Engineering Teams | Pre-built, pre-calibrated **Rig A (Benchtop HIL)** or **Rig B (Pelican-Case Outdoor Rover + RTK-GPS + `ocudu-verify` Pro pre-loaded)** with 1-year NIST-traceable calibration & support. | `$45k – $95k` per turnkey kit (40–55% gross margin) |
| **4. Managed Outdoor Field Trials & DoD Integration** | Government Programs (SBIR/STTR/OTA), Utilities, Mining/Ports, Prime Contractors | Turnkey outdoor demo execution, FCC STA / range spectrum coordination, Feature-OFF vs. Feature-ON A/B field proof-of-performance reports, and custom RU driver bring-up. | `$75k – $300k+` per engagement / SBIR Phase II |

---

## 2. Competitive Moat: Why Competitors Cannot Easily Copy This

1. **First-Mover Standard Lock-In:** Once `O5G-RFC` test IDs (`RFC-L1-001`..`RFC-L4-005`) appear in OCUDU GitHub PRs, O-RU vendor datasheets, and DoD statements of work, your company owns the vocabulary of open 5G conformance.
2. **38 YAML-Toggleable Defense & Mobile Features Already Built:** Competitors only benchmark vanilla throughput. Only your stack can run **automated Feature-OFF vs. Feature-ON outdoor A/B proofs** for anti-jam PRB blanking, EMCON silence, GNSS holdover, PACE failover, convoy attrition (`< 3 s`), and `< 60 s` soldier `.mdl` startup.
3. **Accumulated Ground-Truth RF Dataset:** Every certified radio and outdoor run enriches your Drop Classifier and Sim-to-Real correlation models across real USRPs, O-RUs, and COTS UE chipsets—compounding accuracy over time.
4. **Hardware + Software + Standards Flywheel:** More open-source users → OEMs demand certification → public leaderboard attracts defense/enterprise buyers → buyers purchase turnkey Rigs & Pro Packs → funds even deeper open-source OCUDU support.

---

## 3. Concrete 90-Day Build & Launch Roadmap

### Phase 1 (Days 1–30): Standard Publication, Core MVP & Benchtop Rig A Bring-Up
- **Weeks 1–2 (Software Foundation):**
  - Scaffold `ocudu-verify` repo wrapping existing `5g-testbed` `scripts/run_e2e_baseline.py` and `scripts/run_e2e_ims.py` as **Stage A (`ZMQAdapter`)**.
  - Implement YAML manifest loader, `ab_matrix` YAML feature-toggle switcher (reusing `docs/mobile-ops/YAML_FEATURE_TOGGLES.md` schema), and `scorecard.json` + Ed25519 signing CLI.
  - Implement `ran-probe` (ingesting OCUDU metrics + UHD/OFH counters) and `ue-probe` (Quectel AT/QMI + `iperf3` + `fping` + 10 Hz u-blox ZED-F9P RTK-GPS).
- **Weeks 3–4 (Rig A Assembly & Calibration):**
  - Procure and assemble **Rig A Base Kit (`$18.5k`)** (OCUDU host w/ E810 NIC, Signal Hound VSA, 2x Mini-Circuits RCDAT attenuators, 30 dB safety pads, shielded UE box w/ 4 COTS UEs, PTP/GPSDO).
  - Write SCPI VSA driver (`RFC-L1-001..004`) and Mini-Circuits attenuator driver (`RFC-L1-005`).
  - Publish **`O5G-RFC v0.1`** specification (`docs/hil-testing/`) as an open RFC to the OCUDU community and invite feedback from 3–5 SDR/O-RU vendors.

### Phase 2 (Days 31–60): First 3 Certified Radios, Correlator & Public Leaderboard Launch
- **Weeks 5–6 (First End-to-End `L1-RF` & `L2-CH` Runs):**
  - Execute full `RFC-L1-001..010` (including 24-hour soak) on **3 anchor radios**:
    1. **Ettus USRP B210** (community entry SDR — leveraging `ota-b210-3pc/` knowledge)
    2. **Ettus USRP N310 or X410** (high-BW DPDK SDR)
    3. **1 Commercial Split 7.2x O-RU** (e.g., Benetel / Foxconn / Lite-On loaner unit via vendor partnership)
  - Run first **Feature-OFF vs. Feature-ON A/B HIL benchmark** (`RFC-L2-005` PRB blanking + `RFC-L2-006` EMCON `< 100 ms` VSA proof + `RFC-L2-004` GNSS-loss holdover).
- **Weeks 7–8 (Correlator & Public Portal):**
  - Complete `telemetry_aligned.parquet` 10 ms correlator, Root-Cause Drop Classifier, and automated PDF/GeoJSON/TAK CoT report generator.
  - Launch the **Public OCUDU Radio Compatibility Leaderboard** (static GitHub Pages / web portal fed directly from signed `scorecard.json` bundles) with downloadable **Golden OCUDU YAML Configs** for the first 3 certified radios.
  - File **FCC Part 5 Experimental STA** (or activate CBRS n48 SAS credentials) for Phase 3 outdoor runs.

### Phase 3 (Days 61–90): First Outdoor `L3-OTA` Qualification & Commercial Conversion
- **Weeks 9–10 (Rig B Outdoor Drive-Test):**
  - Deploy **Rig B Rover Kit** outdoors (CBRS n48 or STA n78) and execute `RFC-L3-001..006`: radial coverage curve, 30/60/80 km/h vehicular mobility + VoNR MOS, outdoor handover/IAB relay, 4-hour thermal/VSWR stability, and automated **ZMQ vs. HIL vs. OTA Sim-to-Real Parity Report**.
  - Replay the live outdoor drive-test track in 3D inside **NTPF & TAK Server** (`services/ntpf/`, `services/tak-server/`) and record a 3-minute flagship technical demo video showing live millisecond-synced RF + GPS + gNB telemetry.
- **Weeks 11–12 (Industry Launch & Sales Pipeline):**
  - Publish the flagship whitepaper: *"Closing the 5G Sim-to-Field Gap: First Objective `O5G-RFC` Outdoor & Hardware Benchmark of OCUDU Across SDRs and O-RUs."*
  - Present `O5G-RFC v0.1` + live leaderboard at OCUDU community working groups, O-RAN ALLIANCE plugfests, and DoD 5G working groups (OUSD(R&E) FutureG, DIU, Army C5ISR, Marine Corps Tactical 5G).
  - Onboard **2–3 paid pilot OEM certification partners** (SDR/O-RU vendors eager for the **"OCUDU Field-Verified™"** badge) and pitch **1 Turnkey Rig B / SBIR Phase I/II** customer package.

---

## 4. Immediate Next Actions (This Week)

| Priority | Action | Owner | Deliverable |
| :-: | :--- | :--- | :--- |
| **1** | Review and freeze `O5G-RFC v0.1` thresholds (`docs/hil-testing/O5G_RFC_SPECIFICATION_v0.1.md`) | Chief RAN Architect | Tagged `v0.1-rfc` community release |
| **2** | Reach out to 3 target O-RU/SDR OEMs offering **free founding-partner L1-RF certification** in exchange for loaner hardware + public leaderboard listing | Founder / BD | 2–3 loaner O-RUs/SDRs secured in 14 days |
| **3** | Approve Rig A Base BOM (`$18.5k`) purchase order and initiate FCC STA / CBRS SAS registration | Ops / RF Lead | Hardware arriving by Week 3 |
| **4** | Kick off `ocudu-verify` Stage A (`ZMQ`) + `ab_matrix` prototype inside `5g-testbed` | Software Lead | First automated Feature-OFF vs. ON A/B report running in CI |
