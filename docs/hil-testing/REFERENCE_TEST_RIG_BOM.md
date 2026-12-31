# Reference HIL & Outdoor Drive-Test Rig Bills of Materials (`Rig A` & `Rig B`)

> **Design Goal:** Any lab, SDR/O-RU OEM, university, or defense contractor should be able to build a 100% reproducible, calibrated `O5G-RFC` test rig for **1/10th the cost** of legacy $350k+ telecom box testers—without sacrificing 3GPP TS 38.104 measurement rigor.

---

## 1. Rig A — Benchtop Conductive & HIL Channel-Emulation Rig (`L1-RF` & `L2-CH`)

**Total Estimated Cost:** **`$18,500` (Base L1-RF Kit)** to **`$42,000` (Full L1-RF + L2-CH Channel/Jammer + O-RU Split 7.2x Kit)** *(excluding the DUT radio/O-RU under test)*.

| Subsystem | Recommended Component (COTS) | Qty | Purpose in `O5G-RFC` | Est. Unit Cost (USD) |
| :--- | :--- | :-: | :--- | :-: |
| **OCUDU + 5GC Compute Host** | 1U/Tower Server: AMD EPYC 9124 or Intel Xeon Gold (16–24 cores, `PREEMPT_RT` Linux), 64 GB RAM, Intel E810-XXVDA2 (dual 25GbE w/ PTP IEEE 1588 HW timestamping) | 1 | Hosts OCUDU (`ocucp`/`ocuup`/`odu`), Aether 5GC, Kamailio IMS, `ocudu-verify`, DPDK OFH/UHD | `$4,500 – $6,500` |
| **PTP Grandmaster & Holdover** | Microchip SyncServer S600 / Timebeat OCP-TAP + Rubidium/OCXO or CSAC module + GNSS roof antenna | 1 | Provides `< 100 ns` PTP/10 MHz/1PPS reference; enables `RFC-L2-004` GNSS-loss holdover tests | `$2,500 – $6,000` |
| **Fronthaul Switch (O-RU)** | PTP-aware 10/25GbE L2 Switch (e.g., Dell S5212F-ON or Netgear/FS PTP Class C switch) + 25G SFP28 DACs | 1 | Connects OCUDU E810 NIC to Split 7.2x O-RU with deterministic `< 5 µs` latency | `$2,000 – $4,500` |
| **USB Vector Signal Analyzer** | Signal Hound SM200C (160 MHz IBW, 20 GHz) or BB60D (27 MHz IBW for 20 MHz n78) + SCPI/Spike SDK | 1 | Automated `RFC-L1-001..004` TX power, 256QAM EVM, ACLR, OBUE mask, TDD on/off mask | `$3,900 – $12,900` |
| **Programmable RF Attenuators** | Mini-Circuits RCDAT-6000-90 (0–90 dB, 0.25 dB step, USB/Ethernet) — 1 per MIMO path (2x2 or 4x4) | 2–4 | Automated `RFC-L1-005` REFSENS sweep & `RFC-L2-002` 60 dB near-far control | `$650 ea ($1,300 – $2,600)` |
| **Safety Fixed Attenuators & RF Passive Matrix** | 30 dB 25 W–50 W N-type fixed attenuators (mandatory TX protection), 20 dB directional coupler (VSA tap), 4-way Wilkinson splitter/combiner (0.7–6 GHz), DC blocks, LMR-240/SMA phase-matched cables | 1 Lot | Protects UEs & VSA from PA overload; feeds VSA + UE box simultaneously | `$1,200 – $2,200` |
| **SDR Channel & Jammer Emulator (L2-CH)** | Ettus USRP X310 or N310 (dedicated emulator, separate from DUT) running GNU Radio / GPU TDL-A/B/C fading, Doppler & narrowband jammer | 0–1 | Drives `RFC-L2-001`, `003`, `005` deterministic multipath, Doppler, and EW jamming | `$0 (L1) – $9,500 (L2)` |
| **RF-Shielded UE Test Box** | Desktop RF Shield Box (`>= 80 dB` isolation @ 3.5 GHz) with 4x SMA feedthroughs, filtered USB/Ethernet ports, internal patch antennas or conductive SMA couplers | 1 | Isolates test UEs from macro networks & prevents unintended OTA radiation | `$1,200 – $2,500` |
| **Reference COTS 5G UE Fleet** | 2x Quectel RM520N-GL M.2 5G Modems (in USB3 enclosures w/ 4x SMA) + 1x Google Pixel 8/9 + 1x Samsung Galaxy S24 (test SIMs programmed w/ `00101`) | 4 | Multi-chipset interoperability (`RFC-L1-009`), automated AT/ADB control, VoNR testing | `$1,800 – $2,800` |
| **Smart IP PDU & Env Sensors** | 8-port Switched IP PDU + USB temperature/humidity probe | 1 | Automated cold-boot loops (`RFC-L1-007`) & 24 h thermal soak logging (`RFC-L1-010`) | `$400 – $600` |

---

## 2. Rig B — Outdoor Mobile Drive-Test-in-a-Box Rover Kit (`L3-OTA` & `L4-TAC`)

**Total Estimated Cost:** **`$12,000` (Single-Vehicle Rover + Base Mast)** to **`$28,000` (Multi-Vehicle Tactical/IAB Field Kit)** *(excluding DUT radio/O-RU and vehicle)*.

| Subsystem | Recommended Component (COTS) | Qty | Purpose in `O5G-RFC` | Est. Unit Cost (USD) |
| :--- | :--- | :-: | :--- | :-: |
| **Ruggedized Portable gNB Case** | Pelican 1615/1650 shock-mounted rack + mini-ITX Xeon/EPYC host (E810 NIC) + 24V/48V LiFePO4 battery / inverter + CSAC/GPSDO | 1 | Rapid-deploy outdoor gNB (`< 60 s` `.mdl` startup for `RFC-L4-001`) | `$5,500 – $9,500` |
| **Outdoor Antenna & Mast Kit** | 6–10 m pneumatic/fiberglass tripod mast, 2x2 or 4x4 MIMO n78/n48 directional sector (12–15 dBi) & omni (5–8 dBi) antennas, low-loss LMR-400 coax, inline directional wattmeter / VSWR sensor | 1 | Controlled outdoor radiation pattern + real-time PA forward/reflected power & VSWR telemetry | `$1,800 – $3,500` |
| **Rover Telemetry Node (`ue-probe`)** | Rugged fanless Linux mini-PC or Raspberry Pi 5 + **u-blox ZED-F9P 10 Hz Dual-Band RTK-GPS** (w/ magnetic roof antenna) + 2x Quectel RM520N-GL + 2x Android VoNR/TAK handsets | 1 | Millisecond-aligned 10 Hz RTK-GPS + RSRP/SINR + iperf3 + VoNR MOS ground truth | `$2,200 – $3,800` |
| **Vehicle Roof MIMO Antenna** | Panoram/Poynting 4x4 MIMO 5G + GNSS magnetic/bolt-mount vehicular puck antenna (617–6000 MHz) | 1 | Repeatable, calibrated rover antenna gain pattern at 30–80+ km/h (`RFC-L3-002`) | `$450 – $750` |
| **Portable Spectrum Monitor** | Signal Hound BB60D/SM200C or TinySA Ultra + calibrated omni antenna on tripod | 1 | Pre-test ambient noise floor survey, outdoor OBUE sanity check, live EW power verification | `$1,500 – $4,500` |
| **Tactical Backhaul / PACE Kit (L4)** | Starlink Mini/Flat High-Performance + Silvus/Persistent Systems MANET emulator or secondary LTE/5G dongle + ruggedized 10" Soldier Tablet (ATAK + `.mdl` UI) | 0–1 | Executes `RFC-L4-001..005` soldier UI, PACE failover, and convoy attrition tests | `$0 (L3) – $6,000 (L4)` |

---

## 3. Mandatory RF Attenuation & Hardware-Protection Link Budget (Rig A)

> **CRITICAL SAFETY RULE:** Never connect a gNB/O-RU TX port directly to a UE or VSA without verifying total inline path attenuation! A `24 dBm` (250 mW) indoor O-RU or `37 dBm` (5 W) outdoor O-RU will **instantly destroy** a COTS UE LNA (damage threshold typically `+10` to `+15 dBm`) or VSA front-end (`+20 dBm`).

### Reference Benchtop Link Budget (Example: 24 dBm O-RU → Quectel RM520N UE)

| Path Stage | Nominal Loss / Gain | Power Level at Output | Notes |
| :--- | :-: | :-: | :--- |
| **O-RU / PA TX Port** | — | **`+24.0 dBm`** | Max rated indoor O-RU port power (use 40 dB fixed pad for +37–43 dBm outdoor O-RU) |
| **Fixed 30 dB High-Power Pad (25–50 W)** | `-30.0 dB` | `-6.0 dBm` | **Permanently torqued to DUT TX port**; guarantees safe power even if programmable attenuator resets to 0 dB |
| **20 dB Directional Coupler (Thru)** | `-0.8 dB` | `-6.8 dBm` | Coupled port (`-20 dB`) feeds VSA at `-26.0 dBm` (ideal VSA dynamic range for 256QAM EVM!) |
| **4-Way Splitter/Combiner + Cables** | `-7.2 dB` | `-14.0 dBm` | Includes 6 dB split loss + 1.2 dB insertion/cable loss |
| **Mini-Circuits Prog. Attenuator** | `-45.0 dB` (nominal) | **`-59.0 dBm`** | Sweepable `0–90 dB`: gives UE RSRP range from **`-14 dBm` (cap!)** down to **`-104 dBm` (cell edge)** |
| **Fixed 20 dB Pad at UE Input (optional for > +30 dBm O-RU)** | `-20.0 dB` | **`-79.0 dBm`** | Moves UE dynamic sweep to **`-34 dBm` to `-124 dBm`** (covers full `RFC-L1-005` REFSENS & `RFC-L2-002` near-far!) |

---

## 4. Pre-Test Calibration Checklist

Before signing any `O5G-RFC` Evidence Bundle, the test engineer (or automated pre-flight script) must verify and log:

1. **Cable & Attenuator Path Loss Calibration:** Measure end-to-end S21 insertion loss across the target carrier band (e.g., `3400–3600 MHz`) with a VNA or calibrated CW source + VSA, and store the exact per-port offset table (`path_loss_cal_db.json`) inside `manifest.json`.
2. **VSA Reference & Noise Floor Check:** Confirm VSA 10 MHz external reference lock to Rig A PTP/GPSDO; verify DANL is at least `15 dB` below target ACLR/OBUE limits.
3. **PTP & Host Real-Time Audit:** Verify `ptp4l` RMS offset `< 50 ns`, `phc2sys` offset `< 200 ns`, isolated CPU cores (`isolcpus`/`nohz_full`), C-states disabled, and `cpufreq` locked to `performance`.
4. **Ambient RF Baseline (Outdoor Rig B Only):** Record a 60-second spectrum waterfall (`3300–3800 MHz`) with DUT TX **OFF** to verify zero unexpected co-channel interferers and establish the true outdoor thermal noise floor.

---

## 5. Outdoor RF Regulatory & Spectrum Compliance Checklist (`L3-OTA` & `L4-TAC`)

Never radiate outdoors over the air without valid spectrum authorization. Choose the fastest legal path matching your test location and customer:

| Jurisdiction / Band | Authorization Path | Typical Lead Time | Best Fit |
| :--- | :--- | :--- | :--- |
| **USA — Band n48 (3550–3700 MHz CBRS)** | **CBRS GAA via Certified SAS** (Google, Federated Wireless, CommScope) + FCC Part 96 certified CBSD/O-RU | **1–5 days** (if using Part 96 CBSD) | Fastest legal commercial outdoor n48 testing in the US! |
| **USA — Band n78 / n77 / Tactical (Custom SDR / Non-Part 96 O-RU)** | **FCC Part 5 Experimental License** (Form 442) or **Special Temporary Authority (STA)** for specific lat/lon radius & ERP | **2–6 weeks (STA)** / **2–4 months (Part 5)** | USRP B210/N310/X410, Sidekiq, prototype O-RUs, and custom bands |
| **USA — DoD / Federal Test Ranges** | **NTIA Frequency Assignment / DD Form 1494 + Range Spectrum Manager** (e.g., Yuma, White Sands, Fort Huachuca, Camp Pendleton, NSA/DISA ranges) | **Range-scheduled** | Mandatory for **`L4-TAC` live EW jamming** (never radiate jammers outside an authorized federal EW range!) |
| **EU / UK / International** | National private 5G local licenses (e.g., Germany `3.7–3.8 GHz` BNetzA, UK Ofcom Shared Access `3.8–4.2 GHz`, Japan Local 5G) | **2–6 weeks** | European / APAC OEM partner certification labs |

> **Hard Safety Rule on Jamming (`RFC-L2-005` vs. `RFC-L4-004`):** All non-federal jamming tests **MUST** stay strictly cabled inside **Rig A (`L2-CH`)**. Outdoor radiated jamming (`RFC-L4-004`) is **strictly prohibited** by federal law (`47 U.S.C. § 333`) except under explicit NTIA/DoD range authorization on a controlled government EW test range.
