# Components: backend | voice-agent | mcp-server | caller-agent | simulator | ui
SERVICE ?= backend
DIR = $(if $(filter simulator,$(SERVICE)),sim/broadcast-simulator,apps/$(SERVICE))
IMAGE = $$GOOGLE_CLOUD_LOCATION-docker.pkg.dev/$$GOOGLE_CLOUD_PROJECT/miva/$(SERVICE):dev
CTX = $(if $(filter ui,$(SERVICE)),apps/ui,.)

.PHONY: install test test-fast lint fmt dev eval eval-live eval-scenarios eval-full eval-voice backend voice mcp caller call-test phone-deploy phone-status phone-audio-sample miva-wss miva-turn phone-sim kafka kafka-topics phone-listener simsim-media chaos ingestion neo4j graph-init ingest-incidents ingest-docs knowledge-stats reset-runtime ui ui-test deploy \
        meet-signin meet-harness meet-new meet-join meet-calibrate calendar-auth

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
