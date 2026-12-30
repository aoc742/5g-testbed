# TAKX 5G NTPF Plugin & CoT Gateway — Setup and Operations Guide

This guide explains how to build, install, configure, and operate the **TAKX 5G NTPF Plugin** (`plugins/takx-ntpf-plugin/`) and its companion **NTPF → TAK CoT Gateway** (`services/ntpf-tak-bridge/`) to ingest and visualize live mobile 5G Core/CU/DU/RU/Cell/IAB/UE topology and kinematics inside **TAKX** (TAK Product Center desktop C2 client, v5.8.x).

---

## 1. Architecture Overview

Two complementary integration modes are provided so you can choose between full native TAKX desktop UI controls and zero-build TAK network dissemination:

```mermaid
flowchart LR
    subgraph Core5G["5G Core + Split RAN + IAB Stack (Docker)"]
        NTPF["NTPF Network Function<br/>10.53.1.8:8085 / localhost:8085<br/>3GPP External AF API + WebSocket"]
        BRIDGE["Companion CoT Gateway<br/>ntpf-tak-bridge (10.53.1.9)"]
        NTPF -->|WS + REST| BRIDGE
    end

    subgraph TAKXDesktop["TAKX Desktop Client (Windows / Linux, JDK 17)"]
        PLUGIN["Native TAKX Plugin<br/>takx-ntpf-plugin-1.0.0.jar<br/>@AppPlugin (AAppPlugin)"]
        DOCK["Dockable Swing Control Panel<br/>Layers · Scenarios · Handover · Trace"]
        GLOBE["TAKX 3D Globe<br/>IShapeService (Polylines, RangeFans, Circles)<br/>+ ICotEventSender (MIL-STD-2525)"]
        PLUGIN --> DOCK
        PLUGIN --> GLOBE
    end

    TAKNET["TAK Server / ATAK / WinTAK / iTAK<br/>CoT 2.0 XML (UDP/TCP)"]

    NTPF -->|"GET /3gpp-topology-position/v1/takx-plugin/topology<br/>WS /nntpf-events/v1/stream"| PLUGIN
    BRIDGE -->|"CoT 2.0 XML<br/>UDP Multicast 239.2.3.1:6969 / Unicast / TCP"| TAKNET
    GLOBE -->|"Optional ICotEventSender.broadcastEvent()"| TAKNET
```

| Mode | Component | Best For | Requirements |
| :--- | :--- | :--- | :--- |
| **Mode A (Native Plugin)** | `plugins/takx-ntpf-plugin/` | Rich native TAKX dockable control panel, interactive layer toggles, scenario switching, one-click `Handover`/`Cut BH`/`Trace Path to UPF`, `Fly To`, native `IShapeService` RangeFans & Polylines | TAKX 5.8.x + JDK 17 + TAK.gov Gradle credentials (or offline stub build for CI testing) |
| **Mode B (CoT Gateway)** | `services/ntpf-tak-bridge/` | Instant zero-compile display inside TAKX, ATAK, WinTAK, iTAK, or TAK Server over standard Cursor-on-Target (CoT 2.0 XML) | Running `ntpf` container + Docker or Python 3.12 |

---

## 2. Prerequisites

1. **Running NTPF 5G Core NF** (from `feat/ntpf-5gc` or `feat/takx-ntpf-plugin`):
   ```bash
   make ntpf-up
   curl -s http://localhost:8085/healthz
   ```
2. **For Mode A (Native TAKX Plugin):**
   - **JDK 17** (Eclipse Temurin 17 or Microsoft OpenJDK 17)
   - **TAKX Core 5.8.x** (`https://github.com/TAK-Product-Center/TAKX` or TAK.gov installer)
   - **TAK.gov Artifactory credentials** configured via Gradle (`takRepoUsername` / `takRepoPassword`) for production builds against `gov.takx:platform:5.8.1`
3. **For Mode B (Companion CoT Gateway):**
   - Docker Desktop (or Python 3.12 with `httpx` and `websockets`)

---

## 3. Mode A: Building & Installing the Native TAKX Plugin

### 3.1 Configure TAKX Plugin Install Directory
Per the official `TAK-Product-Center/TAKX` Build Support Plugin (BSP) convention, point `ORG_GRADLE_PROJECT_pluginInstallDir` to your TAKX `plugins` folder:

**Windows PowerShell:**
```powershell
$env:ORG_GRADLE_PROJECT_pluginInstallDir = "C:\path\to\TAKX\deployment\bin\plugins"
```

**Linux / WSL2:**
```bash
export ORG_GRADLE_PROJECT_pluginInstallDir="$HOME/TAKX/deployment/bin/plugins"
```

### 3.2 Build Against Official TAKX 5.8.1 SDK (Production Deployment)
Ensure your TAK.gov credentials are stored in Gradle (as documented in `TAK-Product-Center/TAKX/README.md`), then build and install:

```bash
cd plugins/takx-ntpf-plugin
gradle clean build install -PusePlatformStubs=false
```

This compiles `takx-ntpf-plugin-1.0.0.jar` against `gov.takx:platform:5.8.1` (compile-only, since TAKX provides Platform at runtime) and copies the plugin JAR (plus its `gson` runtime dependency) into `$ORG_GRADLE_PROJECT_pluginInstallDir`.

> **Tip (Offline Verification Without TAK.gov Credentials):**
> To compile and run the full JUnit 5 test suite locally without TAK.gov Artifactory access, run with the default `-PusePlatformStubs=true` flag (or via Docker using `make takx-plugin-test`):
> ```bash
> make takx-plugin-test
> ```

### 3.3 Launch TAKX & Open the 5G NTPF Panel
1. Start **TAKX** normally (`gradlew run` or via your TAKX desktop shortcut).
2. TAKX discovers `org.ocudu.takx.ntpf.NtpfTakxAppPlugin` via its `@AppPlugin` CDI annotation (`family = "ntpf"`, `type = "5g-topology"`).
3. Open **Apps → 5G NTPF Topology & Position** (or click the **5G NTPF** toolbar icon on the right docking rail).
4. In the **5G NTPF Control Panel**:
   - Enter **NTPF URL**: `http://localhost:8085` (or the remote NTPF host IP, e.g., `http://10.53.1.8:8085`).
   - Set **AF ID**: `takx-plugin` (identifies this TAKX workstation on the 3GPP TS 29.522 `/3gpp-topology-position/v1/{afId}/...` API).
   - Click **Connect**.
5. Settings (URL, AF ID, and layer/overlay toggles) automatically persist via TAKX's `AAppPlugin.store()` / `restore()` project state hooks.

### 3.4 Using the TAKX Plugin Controls
- **Layer Filters:** Toggle `CORE`, `CU`, `DU`, `RU`, and `UE` layers independently.
- **Map Overlays:** Toggle `Links` (3GPP protocol polylines), `RF Cells` (`RangeFan` directional sectors / omni `Circle`s), `Geofences`, and `CoT Broadcast` (re-publishes 5G nodes to connected TAK Server / ATAK peers via `ICotEventSender`).
- **Node Table:** Select any Core NF, CU, DU, IAB-DU, RU, or UE and click:
  - **Fly To:** Moves the TAKX 3D globe camera directly to the node's live WGS-84 coordinates (`IGlobeDelegate.goTo`).
  - **Trace Path to UPF:** Calls `GET /3gpp-topology-position/v1/{afId}/paths/{nodeId}` and highlights the complete end-to-end wireless/transport forwarding path across every IAB hop in bright cyan!
- **Live Scenario & Fault Actions:** Switch between `iab-2hop-convoy`, `miab-interdonor`, `nrdc-dual-parent`, `baseline-sa`, and `live-stack`, or trigger live `Handover`, `Cut BH`, and `Restore BH` events directly from TAKX.

---

## 4. Containerized TAK Server & 5G UE End-to-End Connectivity

A dedicated, standards-compliant **`tak-server`** container (`services/tak-server/tak_server.py`, `docker/tak-server/Dockerfile`) is included in `docker-compose.takx.yml` so **every UE on the 5G network (`10.45.0.0/16`)**, **TAKX on the host**, and **`ntpf-tak-bridge`** can connect to a single shared TAK Server.

### 4.1 5G N6 Data-Plane Routing Architecture
`tak-server` is dual-homed across two Docker networks so that UE traffic is **guaranteed to traverse the real 5G NR radio + IAB backhaul + UPF data plane (`oaitun_ue1` → `ogstun`)** instead of shortcutting across the container management bridge:

| Endpoint | Network | Address & Ports | Who Connects |
| :--- | :--- | :--- | :--- |
| **5G UE Data Plane (N6)** | `ocudu_tak_dn_net` (`10.53.25.0/24`) | **`10.53.25.10:8087`** (TCP/UDP), **`:8089`** (TLS), **`:8080`** (HTTP), **`:8443`** (HTTPS) | **All 5G UEs** (`duranta-ue`, `access-ue-*`, OTA phones via `oaitun_ue1` → UPF `10.53.25.2`) |
| **5GC / Bridge Plane** | `ocudu_ran_net` (`10.53.1.0/24`) | **`10.53.1.25:8087`** | `ntpf-tak-bridge` (`10.53.1.9`) streaming live NTPF 5G topology + reverse UE CoT → NTPF sync |
| **Host Workstation** | Host Port Forward | **`localhost:8087`** (TCP/UDP), **`:8089`** (TLS), **`:8080`** (Portal/Marti), **`:8443`** (HTTPS) | **TAKX Desktop**, WinTAK, ATAK, web browser |

### 4.2 Start TAK Server + NTPF CoT Bridge + UE Routing
```bash
# 1. Start NTPF, TAK Server (tak-server), and the NTPF -> TAK CoT Bridge (ntpf-tak-bridge)
make tak-server-up

# 2. Wire the 5G Core UPF (open5gs or aether-dn) and all running UE containers to 10.53.25.10 via oaitun_ue1
make ue-tak-route

# 3. Verify TAK Server portal & active CoT SA objects (should show NTPF 5G nodes immediately!)
curl -s http://localhost:8080/healthz
curl -s http://localhost:8080/Marti/api/cot/active | jq '.count'
```

### 4.3 Connecting Any 5G UE (Real ATAK Phone or Containerized Duranta UE)
- **Physical Android/iOS UEs (OTA B210 / Commercial UE on 5G network):**
  1. Open `http://10.53.25.10:8080/` from the UE over 5G (or download from host `http://localhost:8080/`).
  2. Download and import **`5g-ue-tak-tls.zip`** (encrypted `10.53.25.10:8089:ssl` with auto-generated CA + client `.p12` certs) or **`5g-ue-tak-tcp.zip`** (`10.53.25.10:8087:tcp`).
  3. As soon as the UE connects, `tak-server` immediately replays all active 5G topology CoT objects and all peer UEs, and automatically forwards the UE's own GNSS CoT position back into NTPF (`TAK_NTPF_SYNC_URL=http://10.53.1.8:8085`).
- **Containerized Duranta UEs (`duranta-ue`, `access-ue-*`):**
  ```bash
  docker cp scripts/ue-tak-client.py duranta-ue:/tmp/ue-tak-client.py
  docker exec -it duranta-ue python3 /tmp/ue-tak-client.py \
    --server 10.53.25.10 --port 8087 --uid UE-001010123456780 --callsign 5G-UE-Alpha
  ```
- **Connecting Host TAKX to TAK Server:**
  - Open `http://localhost:8080/` and download **`host-takx-tls.zip`** (`localhost:8089:ssl`), or add a TCP CoT connection to `localhost:8087` directly in TAKX.

### 4.4 Standalone Companion CoT Gateway (Optional Direct Multicast/Unicast)
If you want to send CoT directly without TAK Server (e.g. LAN UDP Multicast `239.2.3.1:6969`):
```bash
services/ntpf/.venv/bin/python services/ntpf-tak-bridge/ntpf_tak_bridge.py \
  --ntpf-url http://127.0.0.1:8085 \
  --mode udp-multicast \
  --tak-host 239.2.3.1 \
  --tak-port 6969
```

---

## 5. MIL-STD-2525D / CoT Symbology & Color Mapping

### 5G Network Node Types → CoT 2.0 Types

| NTPF `nodeType` | Layer | Platform / Condition | CoT Type | Symbology Meaning |
| :--- | :--- | :--- | :--- | :--- |
| `CORE_NRF`, `CORE_AMF`, `CORE_SMF`, `CORE_UPF`, `CORE_LMF`, `CORE_NTPF` | `CORE` | Any | `a-f-G-I-U-C` | Friendly Ground C2 / Core Comms Installation |
| `CU_CP`, `CU_UP` | `CU` | Any | `a-f-G-U-C-S` | Friendly Signal / Control Plane Unit |
| `DONOR_DU`, `DU` | `DU` | Any | `a-f-G-E-S-R` | Friendly Ground Radio / Comms Equipment |
| `IAB_DU`, `MIAB_DU`, `IAB_MT`, `MIAB_MT` | `DU`/`UE` | `AIRBORNE_UAV` or Alt ≥ 45m | `a-f-A-M-F-Q` | Friendly Airborne UAV Relay |
| `IAB_DU`, `MIAB_DU`, `IAB_MT`, `MIAB_MT` | `DU`/`UE` | `GROUND_VEHICLE` | `a-f-G-E-V` | Friendly Mobile Ground Relay Vehicle |
| `RU` | `RU` | Any | `a-f-G-E-S-E` | Friendly RF Sensor / Emitter |
| `UE` | `UE` | Ground / Maritime / Air | `a-f-G-U-U` (or `a-f-A-M-F-Q` if UAV) | Friendly Mobile Terminal / UE |

### 3GPP Protocol Links → TAKX Polyline Colors

| Interface | Plane | Color | Hex |
| :--- | :--- | :--- | :--- |
| `UU_BH_MCG` | RF Backhaul (Primary) | Cyan | `#22D3EE` |
| `UU_BH_SCG` | RF Backhaul (NR-DC Secondary) | Magenta | `#E879F9` |
| `UU_ACCESS` | NR RF Access | Emerald | `#10B981` |
| `F1_C` / `F1_U` | Split RAN Midhaul | Blue | `#60A5FA` / `#3B82F6` |
| `E1` / `XN_C` / `XN_U` | Inter-CU / CU-CP↔CU-UP | Violet | `#A78BFA` / `#C084FC` |
| `N2` / `N3` / `N4` / `SBI` | 5GC Control & User Plane | Amber | `#F59E0B` |
| `O_FH` | Open Fronthaul (DU↔RU) | Teal | `#2DD4BF` |
| Any link with `state = DOWN` | Fault / BH-RLF | Red | `#F43F5E` |

---

## 6. Verification & Troubleshooting

```bash
# 1. Verify NTPF is healthy and serving the 3GPP External AF API
curl -s http://localhost:8085/3gpp-topology-position/v1/takx-plugin/topology | jq '.summary'

# 2. Compile & run JUnit 5 tests for the native TAKX 5.8.1 Java plugin
make takx-plugin-test

# 3. Run pytest suite for the companion CoT 2.0 XML gateway
make takx-bridge-test
```

### Common Issues
- **TAKX plugin does not appear in Apps menu:** Confirm `takx-ntpf-plugin-1.0.0.jar` and `gson-*.jar` were copied into `{TAKX}/deployment/bin/plugins` and check `{TAKX}/deployment/bin/logs/` for CDI/Weld startup messages.
- **Connection refused from TAKX on Windows to WSL2 NTPF:** Ensure `ntpf` is running (`docker compose -f docker-compose.ntpf.yml ps`) and port `8085` is forwarded (`0.0.0.0:8085->8085/tcp`).
- **UDP Multicast not reaching TAKX from Docker Desktop on Windows:** Docker Desktop NAT bridges block LAN multicast forwarding across the Hyper-V virtual switch. Use **UDP Unicast** (`TAK_TRANSPORT_MODE=udp-unicast TAK_HOST=host.docker.internal TAK_PORT=4242`) or run `ntpf_tak_bridge.py` natively on Windows when using multicast (`239.2.3.1:6969`).
