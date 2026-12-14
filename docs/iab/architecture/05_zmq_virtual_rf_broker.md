# Multi-Node ZMQ Virtual RF Channel Broker Architecture

**Component:** `tools/zmq-rf-broker/`  
**Requirement:** `REQ-IAB-SIM-001` (3GPP TS 38.401 §6.11 dynamic multi-hop / multi-parent / mobile IAB validation)

---

## 1. Purpose & Motivation

Both OCUDU (`lib/radio/zmq/`) and Duranta UE (`radio/zmq/`, `oai_zmqdevif`) use blocking 1-to-1 ZeroMQ `REQ`/`REP` sockets per antenna stream (`tx_port` / `rx_port`) exchanging lockstep streams of complex float (`std::complex<float>`, `cf_t`) baseband IQ samples at `23.04 Msps` (Band n78, 20 MHz, 30 kHz SCS, 3/4 FFT).

Because 1-to-1 ZMQ sockets statically hardcode a single DU to a single UE, they cannot test:
1. **Dynamic Parent Discovery:** An IAB-MT scanning multiple DUs (`Donor-DU`, `IAB-Node-1 DU`, `Donor-DU 2`) and choosing the strongest cell with `iab-Support-r16` / `mobileIAB-Support-r18`.
2. **Multi-Hop Isolation (2+ Hops):** Ensuring `Access-UE-2` hears `IAB-Node-2 DU` cleanly while `Donor-DU` is attenuated below noise floor (proving end-to-end traffic genuinely traverses Hop 1 → Hop 2).
3. **Live Parent Migration & Rel-18 `mIAB` Mobility:** Sweeping pathloss dynamically at runtime to trigger RRC measurement reporting, handover, BAP route reconvergence, and inter-donor XnAP migration.
4. **BH RLF Fault Injection:** Dropping a specific backhaul link to `-120 dB` (infinite attenuation) at runtime to verify BH RLF detection, downstream BAP BH RLF Indication, and local rerouting / recovery.
5. **NR-DC Dual-Parent Operation:** Delivering summed IQ signals from both `MCG Donor-DU 1` and `SCG Donor-DU 2` to a single IAB-MT simultaneously.

## 2. Wire Protocol & Lockstep Synchronization Model

OCUDU `radio_zmq` and Duranta `oai_zmqdevif` both follow the standard srsRAN/OCUDU ZMQ IQ handshake:
- **TX side (`ZMQ_REP`):** Waits for a 1-byte request token from the peer RX socket, then replies with a contiguous buffer of `N` complex float (`cf_t`, 8 bytes/sample) samples.
- **RX side (`ZMQ_REQ`):** Sends a 1-byte request token to the peer TX socket, then receives the `cf_t` sample buffer.

The **ZMQ Virtual RF Broker (`zmq-rf-broker`)** acts as the central lockstep IQ crossbar between **N Node-TX endpoints** (connecting as `ZMQ_REQ` to every node's TX `ZMQ_REP` port) and **M Node-RX endpoints** (binding `ZMQ_REP` for every node's RX `ZMQ_REQ` port):

```mermaid
flowchart LR
    DU1["OCUDU Donor-DU 1\nTX (REP) / RX (REQ)"]
    DU2["OCUDU IAB-DU / Donor-DU 2\nTX (REP) / RX (REQ)"]
    BROKER["zmq-rf-broker\nSample-Accurate Matrix Mixer\n+ Live Control API (TCP JSON)"]
    MT1["Duranta IAB-MT 1\nTX (REP) / RX (REQ)"]
    UE1["Duranta Access UE\nTX (REP) / RX (REQ)"]

    DU1 <-->|"IQ Frames (cf_t)"| BROKER
    DU2 <-->|"IQ Frames (cf_t)"| BROKER
    BROKER <-->|"Scaled & Summed IQ"| MT1
    BROKER <-->|"Scaled & Summed IQ"| UE1
```

### Signal Mixing Equation
For every active RX port $j$ at time step $t$ (block size $B$ samples, default `1152` samples = 0.05 ms at 23.04 Msps, or dynamically matched to incoming frame size):

$$y_j[n] = \sum_{i \in \mathcal{T}} g_{i \to j} \cdot x_i[n - d_{i \to j}] + w_j[n]$$

where:
- $g_{i \to j} = 10^{-\text{atten\_db}(i \to j) / 20}$ (linear amplitude gain; `0.0` when `muted` or `atten_db >= 120.0`),
- $d_{i \to j} \ge 0$ is the integer-sample propagation delay ring buffer offset,
- $w_j[n]$ is optional AWGN noise (disabled by default for deterministic CI, configurable in dBFS).

### Lockstep Deadlock Prevention (Late Joiners & Half-Duplex Nodes)
In a multi-node topology, nodes start sequentially (`Donor-DU` → `IAB-MT 1` → `IAB-DU 1` → `Access-UE`). If the broker blocked waiting for an unstarted node, earlier nodes would stall:
- Each node port runs in an **attached/detached state** using non-blocking `zmq_poll` timeouts or per-port worker threads with a shared lockstep sample barrier for **currently attached** nodes.
- Unattached TX ports contribute `0.0` (silence); when a new node connects (e.g., `IAB-DU 1` activates after F1 Setup over wireless backhaul!), it joins the active barrier cleanly on the next block boundary.
- Half-duplex TDD muting sets $g_{i \to j} = 0$ without breaking ZMQ `REQ`/`REP` pacing (zero-padded silent frames keep lockstep alive).

## 3. Runtime Control Plane (TCP Line-Delimited JSON)

The broker exposes a lightweight TCP control server (default `0.0.0.0:5555`) accepting single-line JSON commands so automated tests and scripts can reshape the RF topology live:

| Command | Payload Example | Effect |
| :--- | :--- | :--- |
| `set_link` | `{"cmd":"set_link","tx":"donor_du","rx":"iab_mt_1","atten_db":10.0,"delay_samples":0,"muted":false}` | Sets live pathloss, propagation delay, and mute state for one directed link. |
| `set_bidir` | `{"cmd":"set_bidir","a":"donor_du","b":"iab_mt_1","atten_db":10.0,"delay_samples":0,"muted":false}` | Sets symmetric DL+UL link parameters between two nodes. |
| `cut_link` | `{"cmd":"cut_link","a":"donor_du","b":"iab_mt_1"}` | Injects immediate BH RLF (`muted=true`, `atten_db=140.0`). |
| `status` | `{"cmd":"status"}` | Returns JSON snapshot of all ports, attached status, frame counters, and link matrix. |

## 4. Verification Plan

1. **Unit Tests (`zmq_rf_broker_test` via GTest/CTest):**
   - Linear gain calculation & attenuation accuracy (`0 dB`, `6 dB`, `20 dB`, `120 dB` silence cutoff).
   - Multi-transmitter sample summing without clipping/aliasing.
   - Delay ring buffer integer-sample shift accuracy.
   - Runtime JSON control commands (`set_link`, `set_bidir`, `cut_link`, `status`, malformed JSON resilience).
   - Live in-process ZMQ loopback test with 2 TX + 2 RX ZMQ sockets verifying dynamic routing & link cutting!
2. **Phase 0 E2E Gate:** Run existing `ocudu-du` ↔ `zmq-rf-broker` ↔ `duranta-ue` (on Rel-18.8.0 ASN.1) and pass `make ping-test` with `0%` packet loss.
