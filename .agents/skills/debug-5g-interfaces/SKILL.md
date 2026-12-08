---
name: debug-5g-interfaces
description: >-
  Use this skill when diagnosing failures across 5G interfaces (N2 NGAP, E1 E1AP, F1-C F1AP,
  F1-U GTP-U, N3 GTP-U, or ZeroMQ RF) or attaching gdb to OCUDU or Duranta UE processes.
---

# Debugging 5G Split Interfaces & Processes

## 1. Check Logs by Layer

All components write logs directly to `./logs/` on the host:

| Layer / Interface | Log File(s) | What to Look For |
| :--- | :--- | :--- |
| Core (N2 / N11 / N4) | `logs/open5gs/amf.log`, `smf.log`, `upf.log` | `gNB-N2 accepted`, `Registration complete`, `PDU Session Establishment` |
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
- **Registration Rejected (Auth/PLMN mismatch):** Compare `UE_IMSI`, `UE_KEY`, `UE_OPC` in `.env` against `configs/duranta/ue_zmq.conf`, and `PLMN=00101` / `TAC=7` / `SST=1` across `configs/open5gs/amf.yaml`, `configs/ocudu/cu_cp.yml`, and `configs/ocudu/du_zmq.yml`.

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
