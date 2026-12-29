SHELL := /usr/bin/env bash
COMPOSE := docker compose

.PHONY: help env clone images up down down-2hop down-miab down-phase9 down-nrdc ps check-sctp \
        build-ocudu build-duranta build-all \
        test-ocudu test-duranta test-broker test-all verify-traceability sync-traceability verify-pcap e2e-baseline \
        verify-phase3 verify-phase4 verify-phase5 phase6-2hop verify-phase6 phase7-tdd phase7-miab verify-phase7 phase8-nrdc verify-phase8 verify-ota-hil phase9-ota-sec verify-phase9 status-all commit-phase push-all \
        run-cu-cp run-cu-up run-du run-ue \
        logs-core ping-test \
        shell-core shell-upf shell-cu-cp shell-cu-up shell-du shell-ue \
        dapp-bootstrap dapp-build dapp-plots dapp-deck dapp-profiles \
        dapp-prb-blanking-build dapp-prb-blanking-plots dapp-prb-blanking-deck dapp-prb-blanking-profiles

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
	@echo "  4. make run-ue      Start Duranta UE  (ZMQ -> oaitun_ue1)"
	@echo "  5. make ping-test   Ping Aether N6 Data Network (10.53.20.2) over UE PDU session"
	@echo ""
	@echo "Interactive shells / debugging:"
	@echo "  make shell-core | shell-upf | shell-cu-cp | shell-cu-up | shell-du | shell-ue"
	@echo "  make logs-core      Tail Aether AMF, SMF, UPF (PFCP/BESS), and SIMApp logs"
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

run-cu-cp:
	docker exec -it ocudu-cu-cp ocudu-dev run

run-cu-up:
	docker exec -it ocudu-cu-up ocudu-dev run

run-du:
	docker exec -it ocudu-du ocudu-dev run

run-ue:
	docker exec -it duranta-ue duranta-dev run

logs-core:
	$(COMPOSE) logs -f aether-amf aether-smf aether-upf-pfcp aether-upf-bess aether-simapp

ping-test:
	docker exec $(DOCKER_TTY) duranta-ue bash -lc "ip -4 addr show oaitun_ue1 && ping -I oaitun_ue1 -c 5 10.53.20.2"

shell-core:
	docker exec -it aether-dn bash

shell-upf:
	docker exec -it aether-upf-bess bash

shell-cu-cp:
	docker exec -it ocudu-cu-cp bash

shell-cu-up:
	docker exec -it ocudu-cu-up bash

shell-du:
	docker exec -it ocudu-du bash

shell-ue:
	docker exec -it duranta-ue bash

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
