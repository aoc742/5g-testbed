SHELL := /usr/bin/env bash
COMPOSE := docker compose

.PHONY: help env clone images up down down-2hop down-miab down-phase9 down-nrdc ps check-sctp \
        build-ocudu build-duranta build-all \
        test-ocudu test-duranta test-broker test-all verify-traceability sync-traceability verify-pcap e2e-baseline e2e-ims \
        verify-defense-traceability test-defense verify-defense-configs verify-defense-fast verify-defense \
        setup-mobile-ops-venv verify-mobile-ops-traceability test-mobile-ops-ocudu test-mobile-ops-services verify-mobile-ops-fast verify-mobile-ops \
        test-deconfliction-ocudu test-deconfliction-broker test-deconfliction-services verify-deconfliction-traceability verify-deconfliction-fast e2e-deconfliction verify-deconfliction down-deconfliction \
        test-duranta-outdoor e2e-ue-outdoor-mobility verify-ue-outdoor-mobility \
        verify-phase3 verify-phase4 verify-phase5 phase6-2hop verify-phase6 phase7-tdd phase7-miab verify-phase7 phase8-nrdc verify-phase8 verify-ota-hil phase9-ota-sec verify-phase9 status-all commit-phase push-all \
        ntpf-image ntpf-up ntpf-down ntpf-logs ntpf-test ntpf-local \
        takx-plugin-test takx-plugin-build tak-server-up tak-server-down tak-server-test ue-tak-route takx-bridge-up takx-bridge-down takx-bridge-test \
        dapp-bootstrap dapp-build dapp-plots dapp-deck dapp-profiles \
        dapp-prb-blanking-build dapp-prb-blanking-plots dapp-prb-blanking-deck dapp-prb-blanking-profiles \
        run-cu-cp run-cu-up run-du run-ue run-ue-ims \
        logs-core logs-ims ping-test \
        shell-core shell-upf shell-ims shell-cu-cp shell-cu-up shell-du shell-ue

DOCKER_TTY := $(shell test -t 0 && echo -it)
BUILD_JOBS ?= 6
OCUDU_TEST_TARGETS ?= asn1_rrc_nr_test asn1_f1ap_test asn1_ngap_test asn1_e1ap_test bap_test bap_rt_determinism_test mac_test scheduler_test scheduler_iab_timing_test lower_phy_test du_bearer_test du_iab_bap_test du_iab_ipc_test du_iab_manager_test du_manager_procedure_test du_processor_test du_ue_config_test ue_manager_test cu_cp_iab_auth_test cu_cp_iab_f1_e1_test cu_cp_iab_routing_test cu_cp_iab_nrdc_test cu_cp_test xnap_test f1ap_asn1_packer_test f1ap_cu_test f1ap_du_test e1ap_asn1_packer_test e1ap_cu_cp_test e1ap_cu_up_test ngap_test rrc_ue_test sib_test cu_up_test iab_ipsec_xfrm_test udp_network_gateway_test du_high_cu_iab_routing_test du_high_config_validator_test cu_cp_unit_config_validator_test
OCUDU_TEST_REGEX ?= ^(du_processor_test|du_high_config_validator_test|cu_cp_unit_config_validator_test|lower_phy_test|(asn1_rrc_nr_test|asn1_f1ap_test|asn1_ngap_test|asn1_e1ap_test|bap_test|bap_rt_determinism_test|iab_ipsec_xfrm_test|scheduler_iab_timing_test|iab_mac_elcid_test|mac_dl_sch_pdu|mac_dl_sch_assembler_tester|mac_ul_subpdu|mac_ul_pdu|ul_ccch_codec_test|mac_controller_test|du_bh_rlc_bearer_test|du_iab_bap_test|du_iab_ipc_test|du_iab_manager_test|du_ue_bearer_manager_test|scheduler_iab_bh_lc_test|await_all_ues_tester|du_manager_du_config_update_test|du_manager_du_rrm_config_update_test|du_manager_value_tag_test|du_pws_broadcast_procedure_.*|du_cell_lock_test|du_iab_procedure_test|du_positioning_.*|du_ue_e_cid_measurement_procedure_test|du_processor_test|du_configuration_manager_test|ue_config_tester|ue_deletion_tester|du_ue_ric_config_tester|du_ue_manager_tester|du_ue_manager_rlf_tester|cu_cp_iab_auth_test|cu_cp_iab_f1_e1_test|cu_cp_iab_routing_test|cu_cp_iab_nrdc_test|cu_cp_amf_pooling_test|cu_cp_connectivity_test|cu_cp_inactivity_notification_test|cu_cp_initial_context_setup_.*|cu_cp_inter_cu_.*|cu_cp_inter_du_.*|cu_cp_intra_.*|cu_cp_location_.*|cu_cp_eps_fallback_.*|cu_cp_mocn_test|cu_cp_ntn_tai_info_test|cu_cp_nrppa_test|cu_cp_paging_.*|cu_cp_write_replace_warning_.*|cu_cp_pdu_session_.*|cu_cp_redcap_pdu_session_setup_test|cu_cp_reestablishment_.*|cu_cp_rrc_inactive_.*|cu_cp_setup_.*|cu_cp_ue_context_release_test|cu_cp_ue_context_retrieval_test|cu_cp_xn_served_cells_test|cu_cp_xn_locked_cell_test|cu_cp_xnap_repository_test|cu_cp_area_of_interest_test|xnap_snode_.*|xnap_iab_migration_.*|pdu_session_resource_modification_routine_test|f1ap_asn1_helpers_test|f1ap_asn1_packer_test|f1ap_cu_.*|f1ap_paging_test|f1ap_du_.*|f1_reset_test|hashed_id_calculation_test|e1ap_asn1_packer_test|e1ap_cu_cp_.*|e1ap_cu_up_test|ngap_.*|rrc_asn1_helpers_test|rrc_du_ref_time_r16_test|rrc_du_ssb_arfcn_test|rrc_ue_.*|srs_sib19_test|sib1_iab_test|cu_up_test|udp_network_gateway_tester|du_high_cu_iab_routing_test)\..*)$$
DURANTA_TEST_TARGETS ?= test_asn1_msg test_nr_rlc_am_entity test_ring_buffer test_nr_bap test_nr_bap_ipc test_nr_bap_rt test_nr_bap_ipsec test_nr_mac_iab_ce test_nr_bh_rlc_bap test_nr_ue_ra_procedures nr_rrc_iab_test
DURANTA_TEST_REGEX ?= test_asn1_msg|test_nr_rlc_am_entity|test_ring_buffer|test_nr_bap|test_nr_bap_ipc|test_nr_bap_rt|test_nr_bap_ipsec|test_nr_mac_iab_ce|test_nr_bh_rlc_bap|test_nr_ue_ra_procedures|nr_rrc_iab_test
PROFILE ?= phase0-baseline
PCAP_FLAGS ?=

help:
	@echo "OCUDU (CU-CP/CU-UP/DU) + Duranta UE + Intel Aether 5G Core (SD-Core) Dev Workspace"
	@echo ""
	@echo "First-time setup:"
	@echo "  make env            Create .env from .env.example"
	@echo "  make clone          Clone OCUDU and Duranta repos into ./src/"
	@echo "  make images         Build local dev container images (aether-dn, ocudu-dev, duranta-ue-dev)"
	@echo "  make up             Start Aether 5GC + ZMQ broker + RAN/UE dev containers"
	@echo "  make check-sctp     Verify WSL2 kernel SCTP support inside Docker"
	@echo "  make build-all      Compile OCUDU (ocucp/ocuup/odu) and Duranta (nr-uesoftmodem)"
	@echo ""
	@echo "Incremental C/C++ builds (fast via Ninja + ccache):"
	@echo "  make build-ocudu    Rebuild ocucp, ocuup, odu inside ocudu-cu-cp (shared volume)"
	@echo "  make build-duranta  Rebuild nr-uesoftmodem + oai_zmqdevif inside duranta-ue"
	@echo ""
	@echo "Run split 5G SA stack (in separate terminals, in order):"
	@echo "  1. make run-cu-cp   Start OCUDU CU-CP (N2 -> Aether AMF + E1 + F1-C)"
	@echo "  2. make run-cu-up   Start OCUDU CU-UP (E1 + N3 -> Aether BESS-UPF + F1-U)"
	@echo "  3. make run-du      Start OCUDU DU    (F1-C + F1-U + ZMQ)"
	@echo "  4. make run-ue      Start Duranta UE  (ZMQ -> oaitun_ue1, internet DNN)"
	@echo "     make run-ue-ims  Start Duranta UE  (dual PDU: oaitun_ue1 internet + oaitun_ue2 ims)"
	@echo "  5. make ping-test   Ping Aether N6 Data Network (10.53.20.2) over UE PDU session"
	@echo "     make e2e-ims     Automated E2E VoNR/IMS test (dual PDU, SIP REGISTER, INVITE+RTP+N5 AF, SMS)"
	@echo ""
	@echo "Interactive shells / debugging:"
	@echo "  make shell-core | shell-upf | shell-ims | shell-cu-cp | shell-cu-up | shell-du | shell-ue"
	@echo "  make logs-core      Tail Aether AMF, SMF, AF, UPF (PFCP/BESS), and SIMApp logs"
	@echo "  make logs-ims       Tail Kamailio P/I/S-CSCF, SMSC, PyHSS, and RTPengine logs"
	@echo "  make down           Stop containers (preserves build/ccache volumes)"

env:
	@test -f .env || cp .env.example .env
	@echo ".env ready."

clone:
	@./scripts/clone-repos.sh

images:
	$(COMPOSE) build

up:
	@mkdir -p logs pcaps src
	$(COMPOSE) up -d

down:
	$(COMPOSE) down

down-2hop:
	$(COMPOSE) -f docker-compose.iab-2hop.yml down --remove-orphans

down-miab:
	$(COMPOSE) -f docker-compose.miab-interdonor.yml down --remove-orphans

down-phase9:
	$(COMPOSE) -f docker-compose.iab-phase9.yml down --remove-orphans

down-nrdc:
	$(COMPOSE) -f docker-compose.iab-nrdc.yml down --remove-orphans

ps:
	$(COMPOSE) ps

check-sctp:
	docker exec aether-dn checksctp

build-ocudu:
	docker exec $(DOCKER_TTY) ocudu-cu-cp ocudu-dev build

build-duranta:
	docker exec $(DOCKER_TTY) duranta-ue duranta-dev build

build-all: build-ocudu build-duranta

test-ocudu:
	docker exec ocudu-cu-cp bash -lc "cmake -S /workspace/ocudu -B /workspace/ocudu-build -GNinja -DBUILD_TESTING=ON -DENABLE_ZEROMQ=ON -DCMAKE_C_COMPILER_LAUNCHER=ccache -DCMAKE_CXX_COMPILER_LAUNCHER=ccache && cmake --build /workspace/ocudu-build --target $(OCUDU_TEST_TARGETS) -- -j$(BUILD_JOBS) && ctest --test-dir /workspace/ocudu-build -R '$(OCUDU_TEST_REGEX)' --output-on-failure && /workspace/ocudu-build/tests/unittests/mac/mac_test --gtest_brief=1 && /workspace/ocudu-build/tests/unittests/scheduler/scheduler_test --gtest_brief=1 && /workspace/ocudu-build/tests/unittests/du_manager/du_bearer_test --gtest_brief=1"

test-duranta:
	docker exec duranta-ue bash -lc "cmake -S /workspace/openairinterface5g -B /workspace/duranta-build/test_build -GNinja -DCMAKE_BUILD_TYPE=RelWithDebInfo -DENABLE_TESTS=ON -DSANITIZE_ADDRESS=ON -DOAI_ZMQ=ON -DCMAKE_C_COMPILER_LAUNCHER=ccache -DCMAKE_CXX_COMPILER_LAUNCHER=ccache && cmake --build /workspace/duranta-build/test_build --target $(DURANTA_TEST_TARGETS) -- -j$(BUILD_JOBS) && ctest --test-dir /workspace/duranta-build/test_build -R '$(DURANTA_TEST_REGEX)' --output-on-failure"

test-broker:
	docker run --rm --entrypoint bash -v $(CURDIR)/tools:/tools -w /tools/zmq-rf-broker ocudu-dev:ubuntu24.04 -lc "cmake -S . -B /tmp/broker-build -GNinja -DCMAKE_BUILD_TYPE=RelWithDebInfo && cmake --build /tmp/broker-build -j$(BUILD_JOBS) && ctest --test-dir /tmp/broker-build --output-on-failure"

verify-traceability:
	python3 scripts/verify_traceability.py --check
	python3 scripts/verify_iab_pcap.py --self-test
	python3 scripts/verify_bap_vectors.py --check
	python3 scripts/verify_mac_vectors.py --check

sync-traceability:
	python3 scripts/verify_traceability.py --generate --check

verify-pcap:
	@if command -v tshark >/dev/null 2>&1; then \
		python3 scripts/verify_iab_pcap.py --profile $(PROFILE) --pcap-dir ./pcaps $(PCAP_FLAGS); \
	else \
		if ! docker image inspect iab-tshark-tools:ubuntu24.04 >/dev/null 2>&1; then \
			printf '%s\n' \
				'FROM ubuntu:24.04' \
				'RUN DEBIAN_FRONTEND=noninteractive apt-get update && apt-get install -y --no-install-recommends tshark python3 && rm -rf /var/lib/apt/lists/*' \
				| docker build -t iab-tshark-tools:ubuntu24.04 - ; \
		fi; \
		docker run --rm -v $(CURDIR):/work -w /work iab-tshark-tools:ubuntu24.04 python3 scripts/verify_iab_pcap.py --profile $(PROFILE) --pcap-dir ./pcaps $(PCAP_FLAGS); \
	fi

e2e-baseline:
	python3 scripts/run_e2e_baseline.py --profile $(PROFILE)

e2e-ims:
	python3 scripts/run_e2e_ims.py

verify-phase3:
	python3 scripts/run_phase3_stage1.py

verify-phase4:
	python3 scripts/run_phase4_routing.py

verify-phase5:
	$(MAKE) test-ocudu OCUDU_TEST_TARGETS="bap_test du_iab_ipc_test du_iab_manager_test du_iab_bap_test du_manager_procedure_test e1ap_cu_cp_test e1ap_cu_up_test cu_cp_iab_f1_e1_test cu_up_test du_high_cu_iab_routing_test du_high_config_validator_test mac_test scheduler_test du_bearer_test" OCUDU_TEST_REGEX="^(du_high_config_validator_test|(bap_test|du_iab_ipc_test|du_iab_manager_test|du_iab_bap_test|await_all_ues_tester|du_manager_du_config_update_test|du_manager_du_rrm_config_update_test|du_manager_value_tag_test|du_pws_broadcast_procedure_.*|du_cell_lock_test|du_iab_procedure_test|du_positioning_.*|du_ue_e_cid_measurement_procedure_test|e1ap_cu_cp_.*|e1ap_cu_up_test|cu_cp_iab_f1_e1_test|cu_up_test|du_high_cu_iab_routing_test)\..*)$$"
	$(MAKE) test-duranta DURANTA_TEST_TARGETS="test_nr_bap test_nr_bap_ipc nr_rrc_iab_test" DURANTA_TEST_REGEX="test_nr_bap|test_nr_bap_ipc|nr_rrc_iab_test"
	python3 scripts/run_phase5_1hop.py

phase6-2hop:
	python3 scripts/run_phase6_2hop.py

verify-phase6:
	$(MAKE) test-ocudu OCUDU_TEST_TARGETS="bap_test rlc_tx_am_test du_iab_ipc_test du_iab_manager_test du_iab_bap_test ue_manager_test du_ue_config_test du_manager_procedure_test cu_cp_iab_routing_test cu_cp_iab_f1_e1_test du_high_cu_iab_routing_test cu_cp_test" OCUDU_TEST_REGEX="^((bap_test|rlc_tx_am_test_each_sn_size/rlc_tx_am_test|rlc_tx_am_test_each_sn_size_no_window_segments/rlc_tx_am_test_no_window_segments|du_iab_ipc_test|du_iab_manager_test|du_iab_bap_test|du_ue_manager_tester|du_ue_manager_rlf_tester|ue_config_tester|await_all_ues_tester|du_manager_du_config_update_test|du_manager_du_rrm_config_update_test|du_manager_value_tag_test|du_pws_broadcast_procedure_.*|du_cell_lock_test|du_iab_procedure_test|du_positioning_.*|du_ue_e_cid_measurement_procedure_test|cu_cp_iab_routing_test|cu_cp_iab_f1_e1_test|du_high_cu_iab_routing_test|cu_cp_amf_pooling_test|cu_cp_connectivity_test|cu_cp_inactivity_notification_test|cu_cp_initial_context_setup_.*|cu_cp_inter_cu_.*|cu_cp_inter_du_.*|cu_cp_intra_.*|cu_cp_location_.*|cu_cp_eps_fallback_.*|cu_cp_mocn_test|cu_cp_ntn_tai_info_test|cu_cp_nrppa_test|cu_cp_paging_.*|cu_cp_write_replace_warning_.*|cu_cp_pdu_session_.*|cu_cp_redcap_pdu_session_setup_test|cu_cp_reestablishment_.*|cu_cp_rrc_inactive_.*|cu_cp_setup_.*|cu_cp_ue_context_release_test|cu_cp_ue_context_retrieval_test|cu_cp_xn_served_cells_test|cu_cp_xn_locked_cell_test|cu_cp_xnap_repository_test|cu_cp_area_of_interest_test)\..*)$$"
	$(MAKE) test-duranta DURANTA_TEST_TARGETS="test_nr_bap test_nr_bap_ipc nr_rrc_iab_test test_nr_bh_rlc_bap test_nr_mac_iab_ce test_nr_uci_sss test_asn1_msg test_zmq_radio" DURANTA_TEST_REGEX="test_nr_bap|test_nr_bap_ipc|nr_rrc_iab_test|test_nr_bh_rlc_bap|test_nr_mac_iab_ce|test_nr_uci_sss|test_asn1_msg|test_zmq_radio"
	python3 scripts/run_phase6_2hop.py

phase7-tdd:
	python3 scripts/run_phase7_tdd.py

phase7-miab:
	python3 scripts/run_phase7_miab_interdonor.py

verify-phase7:
	$(MAKE) test-broker
	$(MAKE) test-ocudu OCUDU_TEST_TARGETS="dci_packing_test scheduler_test mac_test uci_pucch_sched_test xnap_test cu_cp_test cu_cp_iab_miab_migration_test du_iab_manager_test du_iab_ipc_test du_cell_manager_test du_bearer_test du_high_cu_iab_routing_test rrc_ue_test f1ap_asn1_packer_test" OCUDU_TEST_REGEX="^(dci_packing_test|(scheduler_iab_.*|iab_mac_elcid_.*|pucch_.*|scheduler_uci_indication_test|xnap_iab_migration_.*|cu_cp_iab_.*|cu_cp_xnap_.*|cu_cp_xn_.*|du_iab_manager_test|du_iab_ipc_test|du_cell_manager_test|du_high_cu_iab_routing_test|du_bearer_test|du_bh_rlc_bearer_test|rrc_asn1_helpers_test|f1ap_asn1_packer_test)\..*)$$"
	$(MAKE) test-duranta DURANTA_TEST_TARGETS="test_nr_bap test_nr_bap_ipc nr_rrc_iab_test test_nr_mac_iab_ce test_nr_ue_dci_2_5" DURANTA_TEST_REGEX="test_nr_bap|test_nr_bap_ipc|nr_rrc_iab_test|test_nr_mac_iab_ce|test_nr_ue_dci_2_5"
	python3 scripts/run_phase7_tdd.py
	python3 scripts/run_phase7_miab_interdonor.py

verify-ota-hil:
	python3 scripts/verify_ota_hil.py --dry-run

phase8-nrdc:
	python3 scripts/run_phase8_nrdc.py

verify-phase8:
	$(MAKE) test-broker
	$(MAKE) test-ocudu OCUDU_TEST_TARGETS="xnap_test cu_cp_iab_nrdc_test cu_cp_iab_routing_test cu_cp_iab_f1_e1_test du_high_cu_iab_routing_test du_iab_manager_test du_iab_ipc_test du_iab_bap_test bap_test bap_rt_determinism_test iab_ipsec_xfrm_test du_high_config_validator_test cu_cp_unit_config_validator_test" OCUDU_TEST_REGEX="^(du_high_config_validator_test|cu_cp_unit_config_validator_test|(xnap_snode_.*|xnap_iab_migration_.*|cu_cp_iab_nrdc_test|cu_cp_iab_routing_test|cu_cp_iab_f1_e1_test|du_high_cu_iab_routing_test|du_iab_manager_test|du_iab_ipc_test|du_iab_bap_test|bap_test|bap_rt_determinism_test|iab_ipsec_xfrm_test)\..*)$$"
	$(MAKE) test-duranta DURANTA_TEST_TARGETS="nr_rrc_iab_test test_nr_bap test_nr_bap_ipc test_nr_bap_rt test_nr_bap_ipsec test_nr_mac_iab_ce" DURANTA_TEST_REGEX="nr_rrc_iab_test|test_nr_bap|test_nr_bap_ipc|test_nr_bap_rt|test_nr_bap_ipsec|test_nr_mac_iab_ce"
	$(MAKE) phase8-nrdc
	$(MAKE) verify-traceability
	$(MAKE) verify-pcap PCAP_FLAGS=--validate-filters

phase9-ota-sec:
	python3 scripts/run_phase9_ota_sec.py

verify-phase9:
	$(MAKE) test-ocudu OCUDU_TEST_TARGETS="mac_test scheduler_test scheduler_iab_timing_test lower_phy_test bap_test bap_rt_determinism_test du_iab_ipc_test du_iab_manager_test iab_ipsec_xfrm_test cu_cp_iab_f1_e1_test cu_up_test du_high_config_validator_test cu_cp_unit_config_validator_test radio_zmq_validator_test radio_realtime_loopback_test ue_manager_test du_bearer_test" OCUDU_TEST_REGEX="^(du_high_config_validator_test|cu_cp_unit_config_validator_test|radio_zmq_validator_test|radio_realtime_loopback_test|lower_phy_test|(iab_mac_elcid_.*|scheduler_iab_.*|bap_test|bap_rt_determinism_test|iab_ipsec_xfrm_test|du_iab_ipc_test|du_iab_manager_test|cu_cp_iab_f1_e1_test|cu_up_test|du_ue_manager_.*|du_bh_rlc_bearer_test)\..*)$$"
	$(MAKE) test-duranta DURANTA_TEST_TARGETS="test_nr_mac_iab_ce test_nr_bap test_nr_bap_ipc test_nr_bap_rt test_nr_bap_ipsec nr_rrc_iab_test" DURANTA_TEST_REGEX="test_nr_mac_iab_ce|test_nr_bap|test_nr_bap_ipc|test_nr_bap_rt|test_nr_bap_ipsec|nr_rrc_iab_test"
	$(MAKE) verify-ota-hil
	python3 scripts/run_phase9_ota_sec.py

status-all:
	@for repo in . src/ocudu src/openairinterface5g; do \
		echo "=== $$repo (branch: $$(git -C $$repo symbolic-ref --short HEAD 2>/dev/null || echo DETACHED)) ==="; \
		git -C $$repo status -s; \
		git -C $$repo log -n 3 --oneline; \
	done

push-all:
	bash scripts/push-iab-branches.sh

commit-phase:
	python3 scripts/commit-iab-phase.py

test-all: verify-traceability test-broker test-ocudu test-duranta

verify-defense-traceability:
	python3 src/ocudu/scripts/verify_defense_traceability.py --check

test-defense:
	docker exec ocudu-cu-cp bash -lc 'set -euo pipefail; \
		cmake --build /workspace/ocudu-build --target \
			defense_crypto_policy_test macsec_protector_test defense_transport_security_test \
			defense_emcon_lpi_test defense_antijam_test defense_timing_sync_supervisor_test \
			defense_ddil_test defense_uac_sib_test defense_isr_tdd_test \
			tactical_bands_test defense_remote_control_test defense_watchdog_test \
			cu_cp_unit_config_validator_test du_high_config_validator_test -- -j$(BUILD_JOBS); \
		for b in \
			tests/unittests/security/defense_crypto_policy_test \
			tests/unittests/ofh/ethernet/macsec_protector_test \
			tests/unittests/gateways/defense_transport_security_test \
			tests/unittests/defense/defense_emcon_lpi_test \
			tests/unittests/scheduler/defense_antijam_test \
			tests/unittests/du_manager/defense_timing_sync_supervisor_test \
			tests/unittests/cu_cp/defense_ddil_test \
			tests/unittests/du_manager/defense_uac_sib_test \
			tests/unittests/apps/units/flexible_du/du_high/defense_isr_tdd_test \
			tests/unittests/ran/tactical_bands_test \
			tests/unittests/apps/services/remote_control/defense_remote_control_test \
			tests/unittests/apps/services/watchdog/defense_watchdog_test \
			tests/unittests/apps/units/o_cu_cp/cu_cp/cu_cp_unit_config_validator_test \
			tests/unittests/apps/units/flexible_du/du_high/du_high_config_validator_test; do \
			echo "=== RUN $$b ==="; \
			/workspace/ocudu-build/$$b --gtest_brief=1; \
		done'

verify-defense-configs:
	docker exec ocudu-cu-cp /workspace/ocudu-build/apps/cu_cp/ocucp --dryrun -c /workspace/ocudu/configs/defense/garrison_fips_cu_cp.yml
	docker exec ocudu-cu-cp /workspace/ocudu-build/apps/cu_cp/ocucp --dryrun -c /workspace/ocudu/configs/defense/tactical_ddil_cu_cp.yml
	docker exec ocudu-du /workspace/ocudu-build/apps/du/odu --dryrun -c /workspace/ocudu/configs/defense/tactical_ew_isr_du.yml

verify-defense-fast: verify-defense-traceability test-defense verify-defense-configs

verify-defense: verify-defense-fast e2e-baseline
	grep -q "\[REDACTED len=32 fp=" logs/ocudu/cu_cp.log && echo "OK: Live DEF-SEC-002 key log redaction verified in logs/ocudu/cu_cp.log"

MOBILE_OPS_PYTEST ?= $(shell if [ -x .venv-mobile-ops/bin/pytest ]; then echo .venv-mobile-ops/bin/pytest; else echo pytest; fi)

setup-mobile-ops-venv:
	python3 -m venv .venv-mobile-ops
	.venv-mobile-ops/bin/pip install --upgrade pip
	.venv-mobile-ops/bin/pip install -r requirements-mobile-ops.txt

verify-mobile-ops-traceability:
	python3 scripts/verify_mobile_ops_traceability.py --check

test-mobile-ops-ocudu:
	docker exec ocudu-cu-cp bash -lc 'set -euo pipefail; \
		cmake --build /workspace/ocudu-build --target \
			mobile_autonomous_rf_test mobile_sync_hop_test mobile_revocation_test mobile_ooda_sidelink_test -- -j$(BUILD_JOBS); \
		for b in \
			tests/unittests/ran/mobile_autonomous_rf_test \
			tests/unittests/scheduler/mobile_sync_hop_test \
			tests/unittests/security/mobile_revocation_test \
			tests/unittests/defense/mobile_ooda_sidelink_test; do \
			echo "=== RUN $$b ==="; \
			/workspace/ocudu-build/$$b --gtest_brief=1; \
		done'

test-mobile-ops-services:
	PYTHONPATH=. $(MOBILE_OPS_PYTEST) -v tests/mobile_ops/

verify-mobile-ops-fast: verify-mobile-ops-traceability test-mobile-ops-ocudu test-mobile-ops-services

verify-mobile-ops: verify-mobile-ops-fast e2e-baseline
	grep -q "\[REDACTED len=32 fp=" logs/ocudu/cu_cp.log && echo "OK: Live DEF-SEC-002 key log redaction verified in logs/ocudu/cu_cp.log"

run-cu-cp:
	docker exec -it ocudu-cu-cp ocudu-dev run

run-cu-up:
	docker exec -it ocudu-cu-up ocudu-dev run

run-du:
	docker exec -it ocudu-du ocudu-dev run

run-ue:
	docker exec -it duranta-ue duranta-dev run

run-ue-ims:
	docker exec -it -e UE_CONFIG=/configs/ue_zmq_broker_ims.conf duranta-ue duranta-dev run

logs-core:
	$(COMPOSE) logs -f aether-amf aether-smf aether-af aether-upf-pfcp aether-upf-bess aether-simapp

logs-ims:
	$(COMPOSE) logs -f ims-pcscf ims-icscf ims-scscf ims-pyhss ims-rtpengine ims-smsc aether-af

ping-test:
	docker exec $(DOCKER_TTY) duranta-ue bash -lc "ip -4 addr show oaitun_ue1 && ping -I oaitun_ue1 -c 5 10.53.20.2"

shell-core:
	docker exec -it aether-dn bash

shell-upf:
	docker exec -it aether-upf-bess bash

shell-ims:
	docker exec -it ims-pcscf bash

shell-cu-cp:
	docker exec -it ocudu-cu-cp bash

shell-cu-up:
	docker exec -it ocudu-cu-up bash

shell-du:
	docker exec -it ocudu-du bash

shell-ue:
	docker exec -it duranta-ue bash

# --- 5G Core Network Topology & Position Function (NTPF) ---
ntpf-image:
	$(COMPOSE) -f docker-compose.ntpf.yml build

ntpf-up:
	$(COMPOSE) -f docker-compose.ntpf.yml up -d --build
	@echo "NTPF SBA + Visualization UI available at http://localhost:$${NTPF_HOST_PORT:-8085}"

ntpf-down:
	$(COMPOSE) -f docker-compose.ntpf.yml down

ntpf-logs:
	$(COMPOSE) -f docker-compose.ntpf.yml logs -f ntpf

ntpf-test:
	@if [ -x services/ntpf/.venv/bin/pytest ]; then \
		PYTHONPATH=services/ntpf services/ntpf/.venv/bin/pytest -v services/ntpf/tests; \
	else \
		PYTHONPATH=services/ntpf python3 -m pytest -v services/ntpf/tests; \
	fi

ntpf-local:
	@if [ -x services/ntpf/.venv/bin/python ]; then \
		PYTHONPATH=services/ntpf services/ntpf/.venv/bin/python -m ntpf.main; \
	else \
		PYTHONPATH=services/ntpf python3 -m ntpf.main; \
	fi

# --- TAKX 5.8.1 Plugin & Companion CoT Gateway ---
takx-plugin-test:
	docker run --rm -v $(CURDIR)/plugins/takx-ntpf-plugin:/workspace -w /workspace gradle:8.10-jdk17 \
		gradle test jar -PusePlatformStubs=true --no-daemon

takx-plugin-build:
	cd plugins/takx-ntpf-plugin && gradle clean build install -PusePlatformStubs=false

takx-bridge-up:
	$(COMPOSE) -f docker-compose.ntpf.yml -f docker-compose.takx.yml up -d --build
	@echo "TAK Server portal: http://localhost:$${TAK_HTTP_PORT:-8080} | CoT TCP :8087 / TLS :8089 | UE N6 IP: 10.53.25.10"

tak-server-up: takx-bridge-up

takx-bridge-down:
	$(COMPOSE) -f docker-compose.takx.yml down

tak-server-down: takx-bridge-down

tak-server-test:
	@if [ -x services/ntpf/.venv/bin/pytest ]; then \
		services/ntpf/.venv/bin/pytest -v services/tak-server/tests; \
	else \
		python3 -m pytest -v services/tak-server/tests; \
	fi

ue-tak-route:
	bash scripts/setup-ue-tak-routing.sh

takx-bridge-test:
	@if [ -x services/ntpf/.venv/bin/pytest ]; then \
		services/ntpf/.venv/bin/pytest -v services/ntpf-tak-bridge/tests; \
	else \
		python3 -m pytest -v services/ntpf-tak-bridge/tests; \
	fi

# =============================================================================
# DeepSig OCUDU AI-RAN Beam Nulling & Interference Cancellation dApp Targets
# =============================================================================
dapp-bootstrap:
	@./scripts/bootstrap_dapp_sdk.sh

dapp-build:
	@./scripts/bootstrap_dapp_sdk.sh --skip-sdk

dapp-plots:
	docker run --rm -v $(CURDIR):/workspace ocudu-dapp-dev:ubuntu24.04 \
		python3 /workspace/scripts/generate_dapp_plots.py \
			--csv-dir /workspace/src/build-beam-nulling/bench_csv \
			--out-dir /workspace/docs/dapp-beam-nulling/images

dapp-deck: dapp-plots
	docker run --rm -v $(CURDIR):/workspace ocudu-dapp-dev:ubuntu24.04 \
		python3 /workspace/docs/dapp-beam-nulling/generate_deck.py

dapp-profiles:
	docker run --rm -v $(CURDIR):/workspace ocudu-dapp-dev:ubuntu24.04 \
		python3 /workspace/dapps/beam-nulling-irc/e3_controller/beam_nulling_e3_controller.py list-profiles

# =============================================================================
# DeepSig OCUDU AI-RAN Class-B PRB Blanking dApp Targets
# =============================================================================
dapp-prb-blanking-build:
	@./scripts/build_prb_blanking_dapp.sh

dapp-prb-blanking-plots:
	docker run --rm -v $(CURDIR):/workspace ocudu-dapp-dev:ubuntu24.04 \
		python3 /workspace/scripts/generate_prb_blanking_plots.py \
			--csv-dir /workspace/src/build-prb-blanking/bench_csv \
			--out-dir /workspace/docs/dapp-prb-blanking/images

dapp-prb-blanking-deck: dapp-prb-blanking-plots
	docker run --rm -v $(CURDIR):/workspace ocudu-dapp-dev:ubuntu24.04 \
		python3 /workspace/docs/dapp-prb-blanking/generate_deck.py

dapp-prb-blanking-profiles:
	docker run --rm -v $(CURDIR):/workspace ocudu-dapp-dev:ubuntu24.04 \
		python3 /workspace/dapps/prb-blanking/e3_controller/prb_blanking_e3_controller.py list-profiles

# =============================================================================
# Co-Located Mobile 5G Network Deconfliction & ICI Resolution (CND-ICI) Targets
# =============================================================================
test-deconfliction-ocudu:
	@CTR=$$(docker ps --format '{{.Names}}' | grep -E '^(ocudu-cu-cp|cu-cp-a)$$' | head -n1); \
	if [ -z "$$CTR" ]; then echo "ERROR: Start either default stack (make up) or deconfliction stack first."; exit 1; fi; \
	docker exec $(DOCKER_TTY) $$CTR bash -lc "cmake -S /workspace/ocudu -B /workspace/ocudu-build -DBUILD_TESTS=ON && cmake --build /workspace/ocudu-build --target defense_antijam_test cell_meas_manager_test -j$(BUILD_JOBS) && /workspace/ocudu-build/tests/unittests/scheduler/defense_antijam_test && /workspace/ocudu-build/tests/unittests/cu_cp/cell_meas_manager/cell_meas_manager_test"

test-deconfliction-broker:
	docker run --rm -v $(CURDIR)/tools/zmq-rf-broker:/tools/zmq-rf-broker:ro ocudu-dev:ubuntu24.04 bash -lc "cmake -S /tools/zmq-rf-broker -B /tmp/broker-build -GNinja -DBUILD_TESTING=ON && cmake --build /tmp/broker-build -j$(BUILD_JOBS) && ctest --test-dir /tmp/broker-build --output-on-failure"

test-deconfliction-services: setup-mobile-ops-venv
	PYTHONPATH=. .venv-mobile-ops/bin/pytest -v tests/deconfliction/

verify-deconfliction-traceability:
	python3 scripts/verify_deconfliction_traceability.py

verify-deconfliction-fast: verify-deconfliction-traceability test-deconfliction-broker test-deconfliction-services test-deconfliction-ocudu

e2e-deconfliction: setup-mobile-ops-venv
	PYTHONPATH=. .venv-mobile-ops/bin/python3 scripts/run_e2e_deconfliction.py

verify-deconfliction: verify-deconfliction-fast e2e-deconfliction

down-deconfliction:
	$(COMPOSE) -f docker-compose.deconfliction.yml down

# =============================================================================
# Duranta UE Outdoor Mobility & Frequency/Timing Drift Resilience Targets
# =============================================================================
test-duranta-outdoor:
	$(MAKE) test-duranta DURANTA_TEST_TARGETS="test_nr_outdoor_mobility test_nr_fo_compensation test_nr_est_delay test_nr_ue_ra_procedures nr_rrc_iab_test" DURANTA_TEST_REGEX="test_nr_outdoor_mobility|test_nr_fo_compensation|test_nr_est_delay|test_nr_ue_ra_procedures|nr_rrc_iab_test"

e2e-ue-outdoor-mobility:
	python3 scripts/run_e2e_ue_outdoor_mobility.py

verify-ue-outdoor-mobility: test-broker test-duranta-outdoor e2e-ue-outdoor-mobility
