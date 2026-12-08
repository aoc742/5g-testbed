SHELL := /usr/bin/env bash
COMPOSE := docker compose

.PHONY: help env clone images up down ps check-sctp \
        build-ocudu build-duranta build-all \
        run-cu-cp run-cu-up run-du run-ue \
        logs-core ping-test \
        shell-core shell-cu-cp shell-cu-up shell-du shell-ue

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
