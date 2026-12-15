SHELL := /usr/bin/env bash
COMPOSE := docker compose

.PHONY: help env clone images up down ps check-sctp \
        build-ocudu build-duranta build-all \
        test-ocudu test-duranta test-broker test-all verify-traceability sync-traceability verify-pcap e2e-baseline \
        run-cu-cp run-cu-up run-du run-ue \
        logs-core ping-test \
        shell-core shell-cu-cp shell-cu-up shell-du shell-ue

BUILD_JOBS ?= 6
OCUDU_TEST_TARGETS ?= asn1_rrc_nr_test asn1_f1ap_test asn1_ngap_test asn1_e1ap_test bap_test mac_test scheduler_test du_bearer_test
OCUDU_TEST_REGEX ?= ^(asn1_rrc_nr_test|asn1_f1ap_test|asn1_ngap_test|asn1_e1ap_test|bap_test|iab_mac_elcid_test|dl_sch_pdu_assembler_test|mac_ul_pdu_test|mac_controller_test|du_bh_rlc_bearer_test|du_ue_bearer_manager_test|scheduler_iab_bh_lc_test)\.
DURANTA_TEST_TARGETS ?= test_asn1_msg test_nr_rlc_am_entity test_ring_buffer test_nr_bap test_nr_mac_iab_ce test_nr_bh_rlc_bap test_nr_ue_ra_procedures
DURANTA_TEST_REGEX ?= test_asn1_msg|test_nr_rlc_am_entity|test_ring_buffer|test_nr_bap|test_nr_mac_iab_ce|test_nr_bh_rlc_bap|test_nr_ue_ra_procedures
PROFILE ?= phase0-baseline

help:
	@echo "OCUDU (CU-CP/CU-UP/DU) + Duranta UE + Open5GS Dev Workspace"
	@echo ""
	@echo "First-time setup:"
	@echo "  make env            Create .env from .env.example"
	@echo "  make clone          Clone OCUDU and Duranta repos into ./src/"
	@echo "  make images         Build the 3 dev container images (open5gs, ocudu-dev, duranta-ue-dev)"
	@echo "  make up             Start all 5 containers (Open5GS running, RAN/UE in dev mode)"
	@echo "  make check-sctp     Verify WSL2 kernel SCTP support inside Docker"
	@echo "  make build-all      Compile OCUDU (ocucp/ocuup/odu) and Duranta (nr-uesoftmodem)"
	@echo ""
	@echo "Incremental C/C++ builds (fast via Ninja + ccache):"
	@echo "  make build-ocudu    Rebuild ocucp, ocuup, odu inside ocudu-cu-cp (shared volume)"
	@echo "  make build-duranta  Rebuild nr-uesoftmodem + oai_zmqdevif inside duranta-ue"
	@echo ""
	@echo "Run split 5G SA stack (in separate terminals, in order):"
	@echo "  1. make run-cu-cp   Start OCUDU CU-CP (N2 + E1 + F1-C)"
	@echo "  2. make run-cu-up   Start OCUDU CU-UP (E1 + N3 + F1-U)"
	@echo "  3. make run-du      Start OCUDU DU    (F1-C + F1-U + ZMQ)"
	@echo "  4. make run-ue      Start Duranta UE  (ZMQ -> oaitun_ue1)"
	@echo "  5. make ping-test   Ping Open5GS UPF (10.45.0.1) over UE PDU session"
	@echo ""
	@echo "Interactive shells / debugging:"
	@echo "  make shell-core | shell-cu-cp | shell-cu-up | shell-du | shell-ue"
	@echo "  make logs-core      Tail Open5GS AMF/SMF/UPF logs"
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

ps:
	$(COMPOSE) ps

check-sctp:
	docker exec open5gs checksctp

build-ocudu:
	docker exec -it ocudu-cu-cp ocudu-dev build

build-duranta:
	docker exec -it duranta-ue duranta-dev build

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
		python3 scripts/verify_iab_pcap.py --profile $(PROFILE) --pcap-dir ./pcaps; \
	else \
		if ! docker image inspect iab-tshark-tools:ubuntu24.04 >/dev/null 2>&1; then \
			printf '%s\n' \
				'FROM ubuntu:24.04' \
				'RUN DEBIAN_FRONTEND=noninteractive apt-get update && apt-get install -y --no-install-recommends tshark python3 && rm -rf /var/lib/apt/lists/*' \
				| docker build -t iab-tshark-tools:ubuntu24.04 - ; \
		fi; \
		docker run --rm -v $(CURDIR):/work -w /work iab-tshark-tools:ubuntu24.04 python3 scripts/verify_iab_pcap.py --profile $(PROFILE) --pcap-dir ./pcaps; \
	fi

e2e-baseline:
	python3 scripts/run_e2e_baseline.py --profile $(PROFILE)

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
	$(COMPOSE) logs -f open5gs

ping-test:
	docker exec -it duranta-ue bash -lc "ip -4 addr show oaitun_ue1 && ping -I oaitun_ue1 -c 5 10.45.0.1"

shell-core:
	docker exec -it open5gs bash

shell-cu-cp:
	docker exec -it ocudu-cu-cp bash

shell-cu-up:
	docker exec -it ocudu-cu-up bash

shell-du:
	docker exec -it ocudu-du bash

shell-ue:
	docker exec -it duranta-ue bash
