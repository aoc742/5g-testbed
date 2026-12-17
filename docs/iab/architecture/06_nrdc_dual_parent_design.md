# NR-DC Simultaneous Dual-Parent IAB-MT Backhaul Architecture (`REQ-IAB-NRDC-001`)

**Requirement Covered:** `REQ-IAB-NRDC-001`  
**3GPP Specifications:**
- **TS 38.401** §6.11.4, §8.15 (NR-DC dual-parent IAB-MT architecture, intra-donor & inter-donor MN/SN SCG, topology adaptation, dual-path BAP routing, and SCG/MCG failure resilience)
- **TS 38.423** §8.3.1–8.3.5, §8.4, §9.1 (XnAP `SNodeAdditionRequest` [7], `SNodeReconfigurationComplete` [8], `SNodeModificationRequest` [9], `SNodeModificationRequired` [10], `SNodeReleaseRequest` [11], `SNodeReleaseRequired` [12], `RRCTransfer` [15] carrying `fast_mcg_recovery_rrc_transfer_sn_to_mn`/`mn_to_sn`, `ScgFailureInformationReport` [40], `ScgFailureTransfer` [42], plus `IABTransportMigrationManagement` [44], `IABTransportMigrationModification` [45], `IABResourceCoordination` [46])
- **TS 38.331** §5.3.5.3, §5.3.5.10, §5.7.3a, §5.7.3b, §6.2–6.3 (`mrdc-SecondaryCellGroupConfig`, `scg-Response`, `SCGFailureInformation`, `MCGFailureInformation-r16`, `bap-Config-r16`, `iab-IP-AddressConfigurationList-r16`, `simultaneousRxTx-IAB-MultipleParents-r17`)
- **TS 38.340** §5.2.1.1–§5.2.1.4, §5.2.1.2a, §5.3, §5.4 (unified MT-BAP dual-CG BH-RLC mapping, DSCP-driven TX splitting, Rel-17 BAP Header Rewriting, `< 50 ms` local fast rerouting, BH RLF Indication suppression)
- **TS 38.473** §8.3, §8.14–8.16 (F1AP BH-RLC channel setup/mod, Proc 32 `BAPMappingConfiguration`, Proc 33 `GNBDUResourceConfiguration`, Proc 34 `IABTNLAddressAllocation`, Proc 35 `IABUPConfigurationUpdate`)
- **TS 38.463** §8.2.9–8.2.10, §9.3 (E1AP Proc 24 `IAB-UPTNLAddressUpdate` and Proc 28 `IABPSKNotification`)
- **TS 38.213 / TS 38.174** §4.2, §14 / §6–7 (Dual-parent `T_delta` timing reference selection & handover on MCG RLF; single-RF TDM H/S/NA vs dual-RF `simultaneousRxTx-IAB-MultipleParents-r17`)
- **TS 33.501** §16 (Dual-IP NDS/IP `NETLINK_XFRM` `rfc4106(gcm(aes))` ESP tunnel mode)

---

## 1. Lean 10-Container Inter-Donor MN/SN Topology

In the 3GPP TS 38.401 §6.11.4 Inter-Donor MN/SN SCG topology, the Master Node (`Donor-CU 1`: `cu-cp-1` + `cu-up-1` + `donor-du-1`) is the F1-terminating anchor for `IAB-Node-1` (`bap = 0x002`), while the Secondary Node (`Donor-CU 2`: `cu-cp-2` + `donor-du-2`) is a non-F1-terminating donor providing SCG backhaul radio leg (`cellGroupId = 1`, PSCell PCI=10). Because SN terminates zero DRBs, `cu-up-2` is omitted from `docker-compose.iab-nrdc.yml` (10 containers total, zero `CAP_SYS_NICE`).

```text
                ┌─────────────────────┐        N2/N3         ┌──────────────┐
                │   Open5GS 5GC       │◄────────────────────►│   cu-cp-1    │◄──E1──► cu-up-1 (10.53.2.11)
                │   (10.53.1.2)       │                      │ (MN gnb=411) │
                └─────────────────────┘                      └──────┬───────┘
                                                                    │ Xn-C (SNodeAdd/Mod/Rel, RRCTransfer, Proc 40/44)
                ┌─────────────────────┐                             ▼
                │   donor-du-1 (MCG)  │◄──── F1-C/F1-U ────► ┌──────────────┐
                │ PCI=1, bap=0x001    │   (10.53.1.12/2.12)  │   cu-cp-2    │◄──F1-C──► donor-du-2 (SCG)
                │ ocudubap0 10.53.3.1 │                      │ (SN gnb=412) │          PCI=10, bap=0x00a
                └──────────┬──────────┘                      └──────────────┘          ocudubap0 10.53.4.1
                           │                                                                   ▲
                           │◄──── Inter-DU BAP-over-UDP Transit (UDP/38474, zero-alloc) ──────►│
                           │                                                                   │
                  ZMQ MCG  │ (donor_du_1 <-> iab_mt_1_mcg)           ZMQ SCG                 │ (donor_du_2 <-> iab_mt_1_scg)
                           ▼                                                                   ▼
                ┌────────────────────────────────────────────────────────────────────────────────┐
                │ IAB-Node-1 Shared Netns (10.53.1.20)                                           │
                │  ├─ Duranta Dual-CG IAB-MT: 1 RRC/NAS + 2 PHY/MAC/RU + unified nr_bap_entity   │
                │  │    └─ oaibap0: ip_mcg (10.53.3.x) + ip_scg (10.53.4.y) + dual-IP XFRM ESP   │
                │  └─ OCUDU IAB-DU-1 (PCI=20): F1-C SCTP multihomed + F1-U UDP 0.0.0.0:2152      │
                └───────────────────────────────────────┬────────────────────────────────────────┘
                                                        │ ZMQ Access (iab_du_1 <-> access_ue_1)
                                                        ▼
                                            ┌──────────────────────┐
                                            │   Access-UE-1        │
                                            │   IMSI ...781        │
                                            └──────────────────────┘
```

---

## 2. Unified Dual-Path BAP Routing, DSCP Split & Rel-17 Header Rewriting

- **MCG Path (`path_id = 0`):**
  - Default traffic (`DSCP = 0`, F1-C SCTP, best-effort `5QI = 9`) maps to `RoutingID(0x001, 0)` with `next_hop = 0x001` (MCG BH-RLC `ch_id = 1` on `cellGroupId = 0`).
  - `Donor-DU 1` routes DL `RoutingID(0x002, 0)` over MCG radio and reroutes `(0x002, 1)` (or SCG fallback) via zero-alloc inter-DU BAP-over-UDP (`10.53.2.32:38474`) to `Donor-DU 2`.
- **SCG Path (`path_id = 1`):**
  - High-priority / QoS-split flows (`DSCP = 46` [EF] / `34` [AF41] / `26` [AF31] or `ip_scg` `10.53.4.y` flows) map to `RoutingID(0x00a, 1)` with `next_hop = 0x00a` (SCG BH-RLC `ch_id = 1` on `cellGroupId = 1`).
  - `Donor-DU 2` routes DL `RoutingID(0x002, 1)` over SCG radio and reroutes `(0x002, 0)` (or MCG fallback) via inter-DU BAP-over-UDP (`10.53.2.12:38474`) to `Donor-DU 1`.
- **Rel-17 BAP Header Rewriting (`TS 38.340 §5.2.1.2a`):**
  - On `Donor-DU 2` (`0x00a`): rerouted UL PDUs `(0x001, 0/1)` are rewritten to `(0x00a, 0/1)` so they terminate locally at `Donor-DU 2`'s `ocudubap0` (`10.53.4.1/24`) and forward via Linux IP routes (`10.53.4.0/24 via 10.53.1.32` / `10.53.2.32`) to `cu-cp-1` / `cu-up-1`.
  - Symmetrically on `Donor-DU 1` (`0x001`): rerouted UL PDUs `(0x00a, 0/1)` are rewritten to `(0x001, 0/1)` to terminate at `Donor-DU 1`'s `ocudubap0` (`10.53.3.1/24`).

---

## 3. Sub-50 ms Single-Parent BH RLF Failover & Phase 9 Guardrails

1. **SCG Failure (`cellGroupId = 1`):**
   - `IAB-MT` fast BH-RLF detector (`iab_nrdc_fast_rlf_ms = 20 ms`) marks `link_up[0x00a] = false` atomically (`< 1 µs`), reroutes all UL packets onto MCG `0x001`, suppresses `IAB_IPC_BH_RLF_DETECTED` because `nr_bap_entity_has_alternate_up_path()` is true, and sends `SCGFailureInformation` (`bh-RLF-r16`) over MCG SRB1 -> MN `cu-cp-1` -> XnAP `ScgFailureInformationReport` (Proc 40) to SN `cu-cp-2`.
   - `Donor-DU 2` simultaneously marks `mt_bap` down and forwards any buffered DL BAP PDUs over UDP transit (`38474`) to `Donor-DU 1`.
2. **MCG Failure (`cellGroupId = 0`):**
   - `IAB-MT` marks `link_up[0x001] = false` atomically, switches `active_timing_cg_id = 1` (`REQ-IAB-OTA-001` without resetting `sfn0_fine_offset_samples`), suppresses `IAB_IPC_BH_RLF_DETECTED`, and transmits `MCGFailureInformation-r16` (`bh-RLF-r16`) over SCG SRB3 -> SN `cu-cp-2` -> XnAP `RRCTransfer` (Proc 15, `fast_mcg_recovery_rrc_transfer_sn_to_mn`) -> MN `cu-cp-1` without triggering `RRCReestablishment` or `IAB-DU` F1 teardown.
   - F1-C SCTP remains alive via non-destructive `SCTP_BINDX_ADD_ADDR` multihoming across `{ip_mcg, ip_scg}`, and F1-U UDP receives on `0.0.0.0:2152`.
3. **Phase 9 Compatibility (`REQ-IAB-OTA-001`, `REQ-IAB-RF-001`, `REQ-IAB-SEC-001`):**
   - Zero heap allocations and zero mutex locks on dual-CG BAP/SHM hot paths (`p99 < 200 µs`, `late_tx_deadlines == 0`).
   - Dual-IP `NETLINK_XFRM` `rfc4106(gcm(aes))` ESP tunnel mode + E1AP Proc 28 (`IABPSKNotification`) protect both `ip_mcg` (`10.53.3.x`) and `ip_scg` (`10.53.4.y`) concurrently.
