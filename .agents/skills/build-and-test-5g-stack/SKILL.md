---
name: build-and-test-5g-stack
description: >-
  Use this skill when building modified OCUDU (CU-CP/CU-UP/DU) or Duranta 5G NR UE code,
  restarting components in the 5-container Docker Compose stack, or verifying end-to-end
  5G SA registration and PDU session data plane connectivity.
---

# Build & Test the OCUDU + Duranta 5G SA Stack

## 1. Confirm Containers and SCTP Are Healthy

```bash
docker compose ps
make check-sctp
```

If containers are not running, bring them up with `make up`.

## 2. Incremental C/C++ Rebuild

Build only the stack that changed (build artifacts and `ccache` persist across runs):

- **OCUDU (`src/ocudu`)** — compiles `ocucp`, `ocuup`, and `odu` into the shared `ocudu-build` volume used by all 3 OCUDU containers:
  ```bash
  make build-ocudu
  ```
- **Duranta UE (`src/openairinterface5g`)** — compiles `nr-uesoftmodem` and `liboai_zmqdevif.so`:
  ```bash
  make build-duranta
  ```
- **Running OCUDU unit tests (optional):**
  ```bash
  docker exec -it ocudu-cu-cp bash -lc "cmake -S /workspace/ocudu -B /workspace/ocudu-build -DBUILD_TESTS=ON && cmake --build /workspace/ocudu-build --target <test_target> -j6 && ctest --test-dir /workspace/ocudu-build -R <pattern> --output-on-failure"
  ```

## 3. Launch Split 5G Stack (In Strict Dependency Order)

Start each component in its own terminal (or background session) and wait for handshake logs before starting the next:

1. **CU-CP (`10.53.1.10`)** — wait for NGAP setup success with Intel Aether AMF (`10.53.1.2`):
   ```bash
   make run-cu-cp
   ```
2. **CU-UP (`10.53.1.11` / `10.53.2.11`)** — wait for E1 Setup Response from CU-CP:
   ```bash
   make run-cu-up
   ```
3. **DU (`10.53.1.12` / `10.53.2.12`)** — wait for F1 Setup Response from CU-CP and cell activation:
   ```bash
   make run-du
   ```
4. **Duranta UE (`10.53.1.20`)** — wait for RRC Connected, Registration Accept, and `oaitun_ue1` IP assignment (or `oaitun_ue1` + `oaitun_ims1` for VoNR/IMS):
   ```bash
   make run-ue          # Baseline internet PDU session (oaitun_ue1)
   make run-ue-ims      # Dual PDU sessions: internet (oaitun_ue1) + ims (oaitun_ims1)
   ```

## 4. End-to-End Verification

Verify user-plane traffic traverses `duranta-ue` → ZMQ → `ocudu-du` → F1-U (`10.53.2.0/24`) → `ocudu-cu-up` → N3 (`10.53.1.3`) → `aether-upf-bess` → N6 (`10.53.20.3`) → `aether-dn` (`10.53.20.2`) / `ims-pcscf` (`10.53.20.20`):

```bash
make ping-test       # Interactive ping to 10.53.20.2 over oaitun_ue1
make e2e-baseline    # Fully automated E2E bring-up, ping, and PCAP verification
make e2e-ims         # Fully automated dual-PDU VoNR + Kamailio IMS + N5 AF QoS + SMSoIMS verification
```

Confirm 0% packet loss to `10.53.20.2` (and `10.53.20.20` for IMS) and inspect `make logs-core`, `make logs-ims`, `./logs/`, or `./pcaps/` if any handshake fails.
