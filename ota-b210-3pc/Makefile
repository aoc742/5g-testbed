SHELL := /usr/bin/env bash

.PHONY: help env render-configs \
        setup-donor setup-iab-node setup-access-ue \
        build-donor build-iab-node build-access-ue \
        preflight-donor preflight-iab-node preflight-access-ue \
        pc1-net pc1-net-down pc1-core pc1-donor pc1-cu-cp pc1-cu-up pc1-du pc1-iperf-server pc1-verify-pcaps \
        pc2-mt pc2-routes pc2-du \
        pc3-ue \
        verify-stage1 verify-stage2 verify-stage3 verify-stage3-ping-only \
        find-usrps

help:
	@echo "========================================================================="
	@echo "3-PC Bare-Metal Ubuntu 24.04 + USRP B210 (10 MHz / 1 PPS) IAB Testbed"
	@echo "========================================================================="
	@echo ""
	@echo "One-time host setup & native UHD build (run per PC role):"
	@echo "  make env                     Create .env from .env.example"
	@echo "  make find-usrps              List attached USRP B210 serial numbers"
	@echo "  sudo make setup-donor        PC1: Install Open5GS, UHD, OCUDU deps & clone OCUDU"
	@echo "  sudo make setup-iab-node     PC2: Install UHD, OCUDU + Duranta deps & clone both"
	@echo "  sudo make setup-access-ue    PC3: Install UHD, Duranta deps & clone Duranta"
	@echo "  make build-donor             PC1: Build OCUDU ocucp, ocuup, odu (UHD=ON)"
	@echo "  make build-iab-node          PC2: Build OCUDU odu + Duranta nr-uesoftmodem (USRP=ON)"
	@echo "  make build-access-ue         PC3: Build Duranta nr-uesoftmodem (USRP=ON)"
	@echo "  make render-configs          Render runtime/configs/ from .env"
	@echo ""
	@echo "Hardware & external 10 MHz / 1 PPS clock preflight checks:"
	@echo "  make preflight-donor         PC1: Verify B210, USB 3.0, 10 MHz lock, 1 PPS, binaries"
	@echo "  make preflight-iab-node      PC2: Verify BOTH B210s, distinct serials, 10 MHz/1 PPS"
	@echo "  make preflight-access-ue     PC3: Verify B210, USB 3.0, 10 MHz lock, 1 PPS, binary"
	@echo ""
	@echo "Stage 1 — PC1 Core + Donor RAN <-> PC2 IAB-MT:"
	@echo "  sudo make pc1-core           PC1 Terminal 1: Start Open5GS 5GC (dual IMSIs)"
	@echo "  sudo make pc1-donor          PC1 Terminal 2: Start CU-CP -> CU-UP -> Donor-DU"
	@echo "  sudo make pc2-mt             PC2 Terminal 1: Start Duranta IAB-MT (B210 #1)"
	@echo "  sudo make verify-stage1      PC2 Terminal 2: Verify oaibap0, /32 routes, RF BAP ping"
	@echo ""
	@echo "Stage 2 — PC2 Colocated IAB-MT <-> IAB-DU IPC SHM & Wireless F1Setup:"
	@echo "  sudo make pc2-du             PC2 Terminal 2: Start OCUDU IAB-DU (B210 #2, PCI=2)"
	@echo "  sudo make verify-stage2      PC2 Terminal 3: Verify /dev/shm mmap, F1-C SCTP, PCI=2"
	@echo ""
	@echo "Stage 3 — PC3 Access-UE -> PC2 IAB-DU -> PC1 5G Core End-to-End Relay:"
	@echo "  sudo make pc1-iperf-server   PC1 Terminal 3: Start iperf3 server on 10.45.0.1:5201"
	@echo "  sudo make pc3-ue             PC3 Terminal 1: Start Duranta Access-UE (IMSI ...781)"
	@echo "  sudo make verify-stage3      PC3 Terminal 2: Verify PCI=2, oaitun_ue1, ping & iperf3"
	@echo ""
	@echo "Debugging / Post-Run Verification:"
	@echo "  sudo make pc1-cu-cp | pc1-cu-up | pc1-du   Run PC1 Donor components individually"
	@echo "  sudo make pc2-routes                       Re-apply PC2 /32 oaibap0 host routes"
	@echo "  make pc1-verify-pcaps                      Run tshark PCAP checks on PC1 pcaps/"

env:
	@test -f .env || cp .env.example .env
	@echo ".env ready. Edit .env to set your USRP B210 serial numbers and RF_MODE."

find-usrps:
	uhd_find_devices --args="type=b200"

render-configs:
	python3 scripts/render-configs.py

setup-donor:
	./scripts/setup-host.sh --role donor

setup-iab-node:
	./scripts/setup-host.sh --role iab-node

setup-access-ue:
	./scripts/setup-host.sh --role access-ue

build-donor:
	./scripts/build-native.sh --role donor

build-iab-node:
	./scripts/build-native.sh --role iab-node

build-access-ue:
	./scripts/build-native.sh --role access-ue

preflight-donor:
	./scripts/preflight-check.sh --role donor

preflight-iab-node:
	./scripts/preflight-check.sh --role iab-node

preflight-access-ue:
	./scripts/preflight-check.sh --role access-ue

pc1-net:
	./scripts/pc1-net-setup.sh

pc1-net-down:
	./scripts/pc1-net-setup.sh --teardown

pc1-core:
	./scripts/pc1-run-core.sh

pc1-donor:
	./scripts/pc1-run-donor.sh all

pc1-cu-cp:
	./scripts/pc1-run-donor.sh cu-cp

pc1-cu-up:
	./scripts/pc1-run-donor.sh cu-up

pc1-du:
	./scripts/pc1-run-donor.sh du

pc1-iperf-server:
	iperf3 -s -B 10.45.0.1 -p 5201

pc1-verify-pcaps:
	python3 ../scripts/verify_iab_pcap.py --profile phase5-1hop --allow-lab-open5gs --pcap-dir ./pcaps

pc2-mt:
	./scripts/pc2-run-iab-mt.sh

pc2-routes:
	./scripts/pc2-configure-routes.sh

pc2-du:
	./scripts/pc2-run-iab-du.sh

pc3-ue:
	./scripts/pc3-run-access-ue.sh

verify-stage1:
	./scripts/verify-stage1-mt.sh

verify-stage2:
	./scripts/verify-stage2-ipc-du.sh

verify-stage3:
	./scripts/verify-stage3-e2e-ue.sh

verify-stage3-ping-only:
	./scripts/verify-stage3-e2e-ue.sh --skip-iperf
