---
name: debug-5g-interfaces
description: >-
  Use this skill when diagnosing failures across 5G interfaces (N2 NGAP, E1 E1AP, F1-C F1AP,
  F1-U GTP-U, N3 GTP-U, or ZeroMQ RF) or attaching gdb to OCUDU or Duranta UE processes.
---

# Debugging 5G Split Interfaces & Processes

## 1. Check Logs by Layer

All components write logs directly to `./logs/` on the host:

| Layer / Interface | Log Source | What to Look For |
| :--- | :--- | :--- |
| Core (N2 / SBI / N4 / N5 / UPF) | `make logs-core` (`docker logs aether-{amf,smf,pcf,af,upf-pfcp,upf-bess,upf-routectl,simapp}`) | `send NG-Setup response`, `handle PDU Session Resource Setup Response`, `createPDUAudio`, `association setup done` |
| Kamailio IMS & VoNR | `make logs-ims` (`docker logs ims-{pcscf,icscf,scscf,smsc,pyhss,rtpengine,dns}`) | Diameter Cx Peer up, `REGISTER 200 OK`, `updatePDUSession-Audio`, RTPengine media relay |
| CU-CP (N2 / E1 / F1-C) | `logs/ocudu/cu_cp.log` | NG Setup, E1 Setup, F1 Setup, RRC Setup / Security Mode |
| CU-UP (E1 / F1-U / N3) | `logs/ocudu/cu_up.log` | E1 Bearer Context Setup, GTP-U tunnel bindings |
| DU (F1-C / F1-U / PHY) | `logs/ocudu/du.log` | F1 Setup, RACH/PRACH detection, PDSCH/PUSCH CRC |

## 2. Inspect Auto-Captured PCAPs

PCAPs are generated in `./pcaps/` (`cu_cp_ngap.pcap`, `cu_cp_e1ap.pcap`, `cu_cp_f1ap.pcap`, `cu_up_f1u.pcap`, `cu_up_n3.pcap`, `du_f1ap.pcap`, `du_f1u.pcap`, `du_mac.pcap`). Open them in Wireshark or inspect live traffic inside any container with `tcpdump`:

```bash
# Example: watch SCTP (N2, E1, F1-C) on ocudu-cu-cp
docker exec ocudu-cu-cp tcpdump -ni any sctp

# Example: watch F1-U GTP-U between DU and CU-UP
docker exec ocudu-du tcpdump -ni any host 10.53.2.11 and udp port 2152
```

## 3. Common Failure Signatures

- **SCTP `Protocol not supported`:** Run `make check-sctp`. If it fails, WSL2 booted without the custom SCTP kernel (`bzImage-sctp` + `modules-sctp.vhdx` in `.wslconfig`).
- **UE fails cell search / sync over ZMQ:**
  - Verify `tx_port` / `rx_port` mirror `tx_channels` / `rx_channels` (`4556` DU→UE, `4557` UE→DU).
  - Verify Band n78 frequency (`dl_arfcn: 632628` == `C = 3489420000L;`) and sample rate (`23.04 Msps` == `E = 1` at 20 MHz / 30 kHz SCS).
  - Wait 2 seconds after stopping `odu` / `nr-uesoftmodem` before restarting so ZMQ TCP sockets release cleanly.
- **Registration Rejected (`allowed nssai list is nil` or Auth/PLMN mismatch):** Verify `configs/aether/simapp.yaml` matches `configs/duranta/ue_*.conf` (`IMSI`, `K`, `OPc`), and confirm `PLMN=00101` / `TAC=7` / `SST=1` / **`SD=0x010203`** (`66051` in OCUDU, `"010203"` in Aether `simapp.yaml` & `nssfcfg.yaml`) are aligned across Core, CU-CP, DU, and UE.
- **AMF `state mismatch` at `DeregistrationInitiated` on rerun:** Run `docker compose restart aether-amf` (done automatically by `make e2e-baseline`) to clear stale in-memory UE FSM state.
- **No N3/N6 data-plane replies from `10.53.20.2` or `10.53.20.20`:** Check `docker logs aether-upf-routectl` to verify BESS learned MACs for `10.53.1.11` (`ocudu-cu-up` on `access`), `10.53.20.2` (`aether-dn` on `core`), `10.53.20.10` (`ims-dns`), and `10.53.20.20` (`ims-pcscf`), and verify return routes `10.45.0.0/16` & `10.46.0.0/16 via 10.53.20.3`.
- **IMS SIP `477/TM` or missing VoNR `DRB 3`:** Verify `ims-pcscf` can reach `aether-af` (`10.53.10.13:7782`), callee SIP UA listens on TCP+UDP (Kamailio `IPSEC_FORWARD_TRYTCP`), and `duranta-ue` routes `10.53.20.0/24` via `oaitun_ims1`.

## 4. Interactive `gdb` Debugging

All RAN and UE containers include `gdb`, `SYS_PTRACE`, `seccomp:unconfined`, and `RelWithDebInfo` symbols:

```bash
# Example: debug OCUDU DU
make shell-du
gdb --args /workspace/ocudu-build/apps/du/odu -c /configs/du_zmq.yml

# Example: debug Duranta UE
make shell-ue
LD_LIBRARY_PATH=/workspace/duranta-build gdb --args /workspace/duranta-build/nr-uesoftmodem -O /configs/ue_zmq.conf --sa
```
