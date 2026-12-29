# Components: backend | voice-agent | mcp-server | caller-agent | simulator | ui
SERVICE ?= backend
DIR = $(if $(filter simulator,$(SERVICE)),sim/broadcast-simulator,apps/$(SERVICE))
IMAGE = $$GOOGLE_CLOUD_LOCATION-docker.pkg.dev/$$GOOGLE_CLOUD_PROJECT/miva/$(SERVICE):dev
CTX = $(if $(filter ui,$(SERVICE)),apps/ui,.)

.PHONY: gke-chaos install test test-fast lint fmt dev eval eval-live eval-scenarios eval-full eval-voice backend voice mcp caller call-test phone-deploy phone-status phone-audio-sample miva-wss miva-turn phone-sim kafka kafka-topics phone-listener simsim-media chaos ingestion neo4j graph-init ingest-incidents ingest-docs knowledge-stats learned forget reset-runtime ui ui-test deploy \
        meet-signin meet-harness meet-new meet-join meet-calibrate calendar-auth \
        infra-help infra-install infra-check infra-login infra-config infra-bootstrap infra-init infra-plan infra-apply infra-output \
        infra-secrets infra-kubeconfig infra-test infra-destroy _infra-vars \
        gke-secrets gke-images gke-deploy gke-up gke-status gke-down gke-learned gke-forget

install:
	uv sync --all-packages

test:
	uv run pytest -q

test-fast:                      # skip the real-Chrome tests
	uv run pytest -q -m "not browser"

lint:
	uv run ruff check . && uv run ruff format --check .

fmt:
	uv run ruff check --fix . && uv run ruff format .

dev:
	docker compose up --build

# Run one component locally without Docker
backend:
	uv run --package miva-backend uvicorn miva_backend.main:app --reload --port 8000
voice:
	uv run --package miva-voice-agent uvicorn miva_voice.main:app --reload --port 8010
mcp:
	uv run --package miva-mcp-server uvicorn miva_mcp.main:app --reload --port 8020
caller:  ## caller agent: phones the on-call ladder (Twilio keys in .env, numbers in policies/phone_directory.yaml)
	uv run --package miva-caller-agent uvicorn miva_caller.main:app --reload --port 8040
call-test:  ## a REAL test call: make call-test EMAIL=you@example.com (must be in policies/phone_directory.yaml)
	uv run --package miva-caller-agent python -m miva_caller call $(EMAIL) --on-air
phone-deploy:  ## miva_phone -> the phone edge VM (scp, tests there, systemd miva-phone.service, rollback on failure)
	apps/phone-edge/deploy/deploy.sh
phone-status:  ## miva_phone's view of the phone (Bluetooth, telephony, calls, contacts cache)
	@curl -sf -H "Authorization: Bearer $$(grep '^PHONE_EDGE_TOKEN=' .env | cut -d= -f2-)" \
		"http://$$(grep '^JEM_DEBIAN_IP=' .env | cut -d= -f2-):8050/status" | python3 -m json.tool
phone-audio-sample:  ## the sample agent's test recording (macOS say): .miva/phone-audio/sample.wav, 24 kHz mono
	mkdir -p .miva/phone-audio
	say -o .miva/phone-audio/sample.aiff "Hello, this is MIVA, the A I operations assistant, testing the virtual microphone on this call. One, two, three, four, five. If you can hear this clearly, the virtual microphone works."
	afconvert -f WAVE -d LEI16@24000 -c 1 .miva/phone-audio/sample.aiff .miva/phone-audio/sample.wav
	rm -f .miva/phone-audio/sample.aiff
miva-wss:  ## the call audio server in Docker (:8070); the phone edge's miva-phone-audio connects to it
	docker compose up -d --build miva-wss && sleep 5 && curl -s http://localhost:8070/healthz; echo
miva-turn:  ## the caller turn-taking service (Silero VAD + Smart Turn v3) in Docker (:8065)
	docker compose up -d --build miva-turn && sleep 5 && curl -s http://localhost:8065/healthz; echo
phone-sim:  ## TEMPORARY: talk to MIVA's caller agent from the browser as a fake phone call (http://localhost:8075)
	docker compose --profile sim up -d --build phone-sim && echo "open http://localhost:8075"
kafka:  ## Kafka in Docker (KRaft, one node); the VM's relay reaches it at 192.168.64.1:9094 (topics: phone-listener)
	docker compose up -d kafka
kafka-topics:  ## each topic's newest offset per partition
	@for t in miva.call-events miva.transcripts miva.agent-events; do \
		docker compose exec -T kafka /opt/kafka/bin/kafka-get-offsets.sh --bootstrap-server kafka:9092 --topic $$t; done
phone-listener:  ## the phone events listener container (live stream + Kafka -> Redis); /healthz on :8060
	docker compose up -d --build phone-listener && sleep 5 && curl -s http://localhost:8060/healthz; echo
sim-media:  ## download + build the simulator video library (needs ffmpeg; see sim/broadcast-simulator/media/manifest.yaml)
	uv run --package miva-simulator python -m miva_simulator.media_fetch
sim:
	uv run --package miva-simulator uvicorn miva_simulator.main:app --reload --port 8001
# Knowledge ingestion (separate service + CLI): Neo4j holds the graph and the four vector collections.
neo4j:  ## Neo4j in Docker (password: NEO4J_PASSWORD in .env); browser UI on http://localhost:7474
	docker compose up -d neo4j
graph-init:  ## schema + the estate's topology (simulator inventory) into Neo4j, then counts; idempotent
	uv run --package miva-backend python -m miva_backend.graphstore
reset-runtime:  ## clear MIVA's runtime incidents, alarms, tickets, activity and chats (graph + Redis); knowledge, topology, users kept. ARGS=--yes skips the prompt; restart the backend after
	uv run --package miva-backend python -m miva_backend.graphstore.reset $(ARGS)
ingestion:
	uv run --package miva-ingestion uvicorn miva_ingestion.main:app --reload --port 8030
ingest-incidents:  ## FILE=... (default: the seed past tickets); DRY=1 for a dry run (no Neo4j, no Gemini)
	uv run python -m miva_ingestion incidents --file $(or $(FILE),apps/ingestion/seed/past_tickets.jsonl) $(if $(DRY),--dry-run) $(if $(FORCE),--force)
ingest-docs:  ## DOCS=... (default: the seed documents + the backend's runbooks); DRY=1, FORCE=1
	uv run python -m miva_ingestion documents $(or $(DOCS),apps/ingestion/seed/documents apps/backend/miva_backend/rag/seed) $(if $(DRY),--dry-run) $(if $(FORCE),--force)
knowledge-stats:
	uv run python -m miva_ingestion stats
learned:  ## the incidents MIVA has learned (SYSTEM=encoder to filter), with the same issue seen again
	uv run python -m miva_ingestion learned $(if $(SYSTEM),--system $(SYSTEM))
forget:  ## forget what MIVA learned from incidents: make forget INC="INC-1005 INC-1017" (their history stays)
	uv run python -m miva_ingestion forget $(INC)
# Demo chaos (the simulator must be running): `make chaos` lists scenarios and what is broken;
# `make chaos-lipsync` breaks it (CH=CH-07 SIDE=A|B|both to aim elsewhere); `make chaos-clear [CH=..]` restores.
# The same buttons: http://localhost:8001/chaos
chaos:
	uv run python -m miva_simulator.chaos list
chaos-%:
	uv run python -m miva_simulator.chaos $* $(if $(CH),--channel $(CH)) $(if $(SIDE),--side $(SIDE))
ui:
	cd apps/ui && npm run dev
ui-test:
	cd apps/ui && npm test && npm run typecheck

COMPONENT ?= all
MODE ?= offline
eval:                           # each AI component vs golden data (evals/golden); MODE=live uses real Jev/Gemini
	uv run python -m evals.run $(if $(PROMPT),--prompt $(PROMPT),--component $(COMPONENT)) --mode $(MODE)

eval-live:                      # costs money: sends the (simulated) golden cases to TypeSafe / Google
	uv run python -m evals.run --component $(COMPONENT) --mode live

eval-scenarios:                 # end-to-end scenarios (runner still a stub)
	uv run python -m evals.runners.run_scenarios --suite smoke

eval-full:
	uv run python -m evals.runners.run_scenarios --suite full

SUITE ?= offline
eval-voice:                     # voice agent evaluated on its own
	cd apps/voice-agent/evals && uv run python -m voice_evals --suite $(SUITE)

# ---- Meet bot, local Mac (visible Chrome, in-page audio bridge) ------------------------------------
meet-signin:                    # one-time: sign the MIVA Google account into .miva/chrome-profile
	uv run --package miva-voice-agent python -m miva_voice signin
meet-harness:                   # fake Meet page on localhost; no Google needed
	uv run --package miva-voice-agent python -m miva_voice harness
meet-new:                       # MIVA creates a Meet, prints the link, and joins it
	uv run --package miva-voice-agent python -m miva_voice new
meet-join:                      # make meet-join URL=https://meet.google.com/xxx-yyyy-zzz
	uv run --package miva-voice-agent python -m miva_voice join $(URL)
meet-calibrate:                 # summarise Meet tile text + speaking changes to fix CALIBRATE selectors
	uv run --package miva-voice-agent python -m miva_voice calibrate $(URL)
calendar-auth:                  # once: let the bot account's Calendar create meetings + send invites
	uv run --package miva-mcp-server python -m miva_mcp.calendar_auth

deploy:
	docker build -f $(DIR)/Dockerfile -t $(IMAGE) $(CTX) && docker push $(IMAGE)
	gcloud run deploy miva-$(SERVICE) --image $(IMAGE) --region $$GOOGLE_CLOUD_LOCATION --update-env-vars GOOGLE_GENAI_USE_VERTEXAI=true

# ================================================================ GCP infrastructure (GKE Autopilot, Terraform)
# Steps: infra-install -> infra-check -> infra-login -> infra-config -> edit envs/$(ENV).tfvars -> infra-bootstrap -> infra-init
#        -> infra-plan -> infra-apply -> infra-secrets -> infra-kubeconfig.   Details: infra/terraform/README.md
ENV ?= staging
TF_DIR := infra/terraform
# gcloud's own bin (Homebrew keeps gke-gcloud-auth-plugin there, off PATH): kubectl needs the plugin
GCLOUD_BIN := $(shell d=$$(command -v gcloud) && dirname "$$(readlink -f "$$d")")
export PATH := $(PATH)$(if $(GCLOUD_BIN),:$(GCLOUD_BIN))
TF_VARS := envs/$(ENV).tfvars
TF_BACKEND := envs/$(ENV).gcs.tfbackend
tfvar = $(shell sed -nE 's/^$(1) *= *"([^"]+)".*/\1/p' $(TF_DIR)/$(TF_VARS) 2>/dev/null)

infra-help:  ## the GCP deploy steps, in order
	@grep -E '^(infra|gke)-[a-z-]+:.*## ' Makefile | sed -E 's/:.*## /|/' | awk -F'|' '{printf "  make %-18s %s\n", $$1, $$2}'

infra-install:  ## install the missing tools (macOS: Homebrew); DRY_RUN=1 only shows what it would install
	@$(TF_DIR)/scripts/install.sh

infra-check:  ## are terraform, gcloud, kubectl, the GKE auth plugin and helm installed, and is gcloud signed in?
	@$(TF_DIR)/scripts/check.sh

infra-login:  ## sign in to gcloud and give Terraform application default credentials (skips what's done)
	@if [ -n "$$(gcloud auth list --filter=status:ACTIVE --format='value(account)' 2>/dev/null)" ]; then \
	  echo "ok    gcloud is signed in"; else gcloud auth login; fi
	@if gcloud auth application-default print-access-token >/dev/null 2>&1; then \
	  echo "ok    application default credentials"; else \
	  echo "On Google's consent page tick 'See, edit, configure and delete your Google Cloud data' (or Select all)."; \
	  gcloud auth application-default login || { \
	    echo "Not signed in. Run make infra-login again and tick that box (or: gcloud auth application-default login --no-browser)"; exit 1; }; fi
	@if [ -f $(TF_DIR)/$(TF_VARS) ] && [ -n "$(call tfvar,project_id)" ]; then \
	  gcloud config set project $(call tfvar,project_id) && \
	  gcloud auth application-default set-quota-project $(call tfvar,project_id); fi

infra-config:  ## ENV=staging (or prod): envs/<env>.tfvars + .gcs.tfbackend from the examples (never overwrites)
	@cd $(TF_DIR) && for f in $(TF_VARS) $(TF_BACKEND); do \
	  if [ -f $$f ]; then echo "keep   $(TF_DIR)/$$f"; else cp $$f.example $$f && echo "made   $(TF_DIR)/$$f"; fi; done
	@echo "Now edit $(TF_DIR)/$(TF_VARS) (project_id, region, domain, github_repository, alert_email), then: make infra-bootstrap ENV=$(ENV)"

infra-bootstrap: _infra-vars  ## once per project: the versioned state bucket; writes its name into the .gcs.tfbackend
	gcloud config set project $(call tfvar,project_id)
	cd $(TF_DIR)/bootstrap && terraform init -input=false && \
	  terraform apply -var project_id=$(call tfvar,project_id) -var region=$(call tfvar,region)
	@printf 'bucket = "%s"\nprefix = "miva/$(ENV)"\n' "$$(cd $(TF_DIR)/bootstrap && terraform output -raw state_bucket)" > $(TF_DIR)/$(TF_BACKEND)
	@echo "wrote $(TF_DIR)/$(TF_BACKEND). Next: make infra-init ENV=$(ENV)"

infra-init: _infra-vars  ## terraform init against this environment's state bucket
	cd $(TF_DIR) && terraform init -input=false -reconfigure -backend-config=$(TF_BACKEND)

infra-plan: _infra-vars  ## what would change; saves the plan for infra-apply
	cd $(TF_DIR) && terraform plan -input=false -var-file=$(TF_VARS) -out=$(ENV).tfplan

infra-apply:  ## apply exactly the plan infra-plan saved (first run ~15-20 min; a stale plan is refused)
	@test -f $(TF_DIR)/$(ENV).tfplan || { echo "no saved plan: run make infra-plan ENV=$(ENV) first"; exit 1; }
	cd $(TF_DIR) && terraform apply -input=false $(ENV).tfplan
	@echo "Next: make infra-secrets ENV=$(ENV), and the DNS records in: make infra-output"

infra-output:  ## outputs: cluster, registry, NAT IP for Aura, DNS records, GitHub variables
	cd $(TF_DIR) && terraform output

infra-secrets: _infra-vars  ## which Secret Manager secrets are still empty, and how to fill one
	@$(TF_DIR)/scripts/secrets.sh $(ENV)

infra-kubeconfig:  ## kubectl credentials for the cluster (IAM-checked DNS endpoint)
	cd $(TF_DIR) && $$(terraform output -raw get_credentials) && kubectl get namespaces

infra-test:  ## offline: fmt + validate + terraform test, Google provider mocked (no account needed)
	cd $(TF_DIR) && export TF_DATA_DIR=.terraform-test && terraform fmt -check -recursive && \
	  terraform init -backend=false -input=false >/dev/null && \
	  terraform validate && terraform test

infra-destroy: _infra-vars  ## delete this environment (Terraform asks first; prod keeps deletion protection)
	cd $(TF_DIR) && terraform destroy -var-file=$(TF_VARS)

_infra-vars:
	@test -f $(TF_DIR)/$(TF_VARS) || { echo "missing $(TF_DIR)/$(TF_VARS): run make infra-config ENV=$(ENV)"; exit 1; }

# ================================================================ MIVA on the cluster (images + Helm)
# After infra-apply:  gke-secrets -> gke-up (= gke-images + gke-deploy) -> gke-status.
# To stop paying:     gke-down (uninstall, then terraform destroy). A rebuild is infra-plan + infra-apply + gke-up.
CHART := deploy/helm/miva
TAG_FILE := .miva/deploy/$(ENV).tag
GIT_TAG := $(shell git rev-parse --short=12 HEAD 2>/dev/null)$(shell test -z "$$(git status --porcelain 2>/dev/null)" || date +-dirty-%Y%m%d%H%M%S)
IMAGE_TAG = $(or $(TAG),$(GIT_TAG))
DEPLOY_TAG = $(or $(TAG),$(shell cat $(TAG_FILE) 2>/dev/null))

gke-secrets: _infra-vars  ## copy the keys you keep in .env into the empty Secret Manager secrets (values never printed); UPDATE=NAME,... renews those
	@uv run python deploy/scripts/secrets_from_env.py $(ENV) $(if $(UPDATE),--update $(UPDATE))

gke-images: _infra-vars  ## build + push every image on Cloud Build (tag = git sha, -dirty-<time> with local changes)
	deploy/scripts/images.sh $(IMAGE_TAG)
	@mkdir -p $(dir $(TAG_FILE)) && echo $(IMAGE_TAG) > $(TAG_FILE) && echo "built $(IMAGE_TAG). Next: make gke-deploy ENV=$(ENV)"

gke-deploy: _infra-vars  ## helm upgrade --install MIVA with the last built images (or TAG=...)
	@test -n "$(DEPLOY_TAG)" || { echo "no images yet: make gke-images ENV=$(ENV)"; exit 1; }
	@cd $(TF_DIR) && $$(terraform output -raw get_credentials) >/dev/null 2>&1
	@for ns in miva sim; do kubectl create namespace $$ns --dry-run=client -o yaml | kubectl apply -f - >/dev/null; done
	uv run python deploy/scripts/gen_values.py $(ENV)
	helm upgrade --install miva $(CHART) -n miva -f $(CHART)/values-$(ENV).gen.yaml \
	  --set global.imageTag=$(DEPLOY_TAG) --wait --timeout 15m --force-conflicts
	@$(MAKE) --no-print-directory gke-status ENV=$(ENV)

gke-up: gke-images gke-deploy  ## build the images, then deploy them

gke-status:  ## pods, the Gateway, the certificate, and the consoles' URL
	@kubectl get pods -n miva -o wide 2>/dev/null; kubectl get pods -n sim 2>/dev/null
	@kubectl get gateway,httproute -n miva 2>/dev/null
	@cd $(TF_DIR) && gcloud certificate-manager certificates list --format='table(name,managed.state,managed.domains)' 2>/dev/null; \
	  echo "consoles: $$(terraform output -raw consoles_url)  (admin password: gcloud secrets versions access latest --secret AUTH__BOOTSTRAP_PASSWORD)"

# The demo's chaos on the cluster (the simulator has no public control route): run the chaos CLI inside its pod
# (the venv's python: `uv run` would try to re-sync the venv on the read-only root filesystem).
#   make gke-chaos                       list the scenarios and what is broken
#   make gke-chaos S=pod-crash           CH-11 side A's playout pod crashes (on air from B, unprotected)
#   make gke-chaos S=pod-crash-both      both sides' playout pods crash (CH-11 off air)
#   make gke-chaos S=clear [CH=CH-11]    no faults, side A back on air
gke-chaos:
	@kubectl exec -n sim deploy/simulator -- /app/.venv/bin/python -m miva_simulator.chaos \
	  $(or $(S),list) --url http://localhost:8080 $(if $(CH),--channel $(CH)) $(if $(SIDE),--side $(SIDE))

# The learning loop on GKE (the ingestion pod owns the graph):
#   make gke-learned [SYSTEM=encoder]          what MIVA has learned (and the same issue seen again)
#   make gke-forget INC="INC-1005 INC-1017"    forget them, so the next one is learned from scratch (history stays;
#                                              the seed job re-adds seeded tickets on the next deploy)
gke-learned:
	@kubectl exec -i -n miva deploy/ingestion -- sh -s learned $(if $(SYSTEM),--system $(SYSTEM)) < deploy/scripts/ingestion_cli.sh
gke-forget:
	@test -n "$(INC)" || (echo 'usage: make gke-forget INC="INC-…"' && exit 2)
	@kubectl exec -i -n miva deploy/ingestion -- sh -s forget $(INC) < deploy/scripts/ingestion_cli.sh

gke-down: _infra-vars  ## stop paying: uninstall MIVA (load balancer, disks), then terraform destroy everything
	-helm uninstall miva -n miva --wait --timeout 10m
	-kubectl delete pvc --all -n miva --wait --timeout=5m
	@echo "waiting for GKE to remove the load balancer's network endpoint groups..." && sleep 60
	cd $(TF_DIR) && terraform destroy -var-file=$(TF_VARS)
