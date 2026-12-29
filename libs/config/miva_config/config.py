"""MIVA configuration — the one place to change project, model and runtime settings.

- Values in this file are checked in. Edit them here.
- Secrets (API keys, tokens, webhook URLs, accounts) live in `.env` only, which is git-ignored.
  See `.env.example` for the list.
- Any value here can still be overridden by an environment variable of the same name in UPPER_CASE
  (docker compose and Cloud Run use this for service URLs). Don't put non-secrets in `.env`.
  Nested groups use a double underscore: MEET__HEADLESS=true, LOGGING__LEVEL=DEBUG.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]
RUNTIME_DIR = REPO_ROOT / ".miva"  # local runtime state (logs, Chrome profile, keyframes); git-ignored


# ==================================================================== Observability
class LoggingSettings(BaseModel):
    level: str = "INFO"
    dir: Path = RUNTIME_DIR / "logs"  # one sub-folder per service
    json_format: bool = True  # JSON lines (Cloud Logging compatible); False -> human-readable console
    to_console: bool = True
    to_file: bool = True
    rotation: Literal["size", "time"] = "size"
    max_bytes: int = 50 * 1024 * 1024  # size rotation
    when: str = "midnight"  # time rotation
    backup_count: int = 14  # rotated files kept (gzip-compressed)
    sinks: list[str] = Field(default_factory=list)  # extra log sinks, e.g. ["otlp"]


class TracingSettings(BaseModel):
    exporters: list[str] = Field(default_factory=list)  # "console" | "otlp" | "langfuse"
    sample_ratio: float = 1.0
    otlp_endpoint: str = "http://localhost:4318"  # generic OTLP/HTTP collector (traces: /v1/traces, logs: /v1/logs)
    langfuse_host: str = "https://cloud.langfuse.com"  # or your self-hosted Langfuse


# ==================================================================== Voice agent
class MeetSettings(BaseModel):
    chrome_channel: str = "chrome"  # installed Google Chrome; "chromium" for Playwright's bundled build
    chrome_profile_dir: Path = RUNTIME_DIR / "chrome-profile"  # signed-in MIVA account lives here
    headless: bool = False  # local Mac: visible window. VM: false too, but under Xvfb
    # None = the page fills Chrome's window (local Mac: fits your screen, resizable). The VM sets 1920x1080 so the
    # Xvfb window and the page match.
    viewport_width: int | None = None
    viewport_height: int | None = None
    audio_backend: Literal["page", "pulse"] = "page"  # page = in-browser hooks (Mac + Linux); pulse = Linux VM
    selector_profile: Literal["meet", "fake"] = "meet"  # "fake" = local harness page (tests, offline dev)
    bot_display_name: str = "MIVA"
    # Mute the bot's tab output. The page bridge taps audio inside the page, so nothing needs to reach the Mac
    # speakers; muting stops the meeting echoing back into a phone or laptop joined from the same room.
    mute_output: bool = True
    # Click "Admit" for anyone in the lobby. Off by default; `make meet-new` turns it on for meetings MIVA creates.
    auto_admit: bool = False
    auto_admit_poll_s: float = 1.0
    join_timeout_s: float = 60.0
    speaker_poll_ms: int = 150
    roster_poll_s: float = 2.0
    roster_report_s: float = 30.0  # the roster goes to the backend on every change and at least this often
    roster_stale_s: float = 120.0  # backend: no roster for this long -> the call's participants are unknown


class AudioSettings(BaseModel):
    sample_rate: int = 16_000  # Gemini Live input: 16 kHz mono PCM16
    output_sample_rate: int = 24_000  # Gemini Live output
    frame_ms: int = 30
    vad_threshold_dbfs: float = -45.0
    vad_min_speech_ms: int = 240
    vad_hangover_ms: int = 600  # silence that ends a speech segment
    # Long speech (or steady background sound above the threshold) is split so its transcript, and the wake word in
    # it, comes soon: after this, at the first breath-pause; and at the max regardless.
    vad_split_after_ms: int = 6_000
    vad_max_segment_ms: int = 15_000
    ring_buffer_s: float = 30.0  # rolling audio kept for "MIVA, ..." hand-off


class KeyframeSettings(BaseModel):
    poll_interval_s: float = 0.5
    phash_threshold: int = 8  # bits out of 64 (layout)
    color_threshold: float = 8.0  # mean abs diff of a 32x18 colour thumbnail, 0..255 (same-template slides)
    fine_change_ratio: float = 0.002  # share of changed pixels at 320x180 (new text; ~2+ lines)
    settle_frames: int = 3  # consecutive matching frames before a change is saved
    min_interval_s: float = 3.0
    retention_hours: int = 24
    store_dir: Path = RUNTIME_DIR / "keyframes"
    jpeg_quality: int = 80
    send_latest_n: int = 3  # keyframes attached when someone calls MIVA


class ConversationSettings(BaseModel):
    wake_words: list[str] = Field(default_factory=lambda: ["miva", "meeva", "mee va", "neva"])
    engaged_window_s: float = 25.0
    recent_transcript_s: float = 120.0
    context_budget_ms: int = 250  # each context source must answer within this or is skipped
    brief_refresh_s: float = 3.0  # on an incident's bridge: re-read its live brief this often (changes go to Live)
    pre_wake_audio_s: float = 0.4  # audio kept before the wake word starts
    transcriber_idle_close_s: float = 20.0  # close the streaming transcriber after this much silence
    live_warm: bool = False  # never keep Gemini Live open while idle
    tools_enabled: bool = True  # Live may call MCP tools (cfg.mcp_url); MIVA still talks if the server is down
    transcript_dir: Path = RUNTIME_DIR / "transcripts"  # JSONL per meeting session


class ToolSettings(BaseModel):
    """MCP tool adapters (non-secret). Keys live in .env: TAVILY_API_KEY, GOOGLE_OAUTH_CLIENT_ID/SECRET,
    GOOGLE_CALENDAR_REFRESH_TOKEN (written by `make calendar-auth`)."""

    tavily_url: str = "https://api.tavily.com"
    web_max_results: int = 5
    web_content_max_chars: int = 3000  # per result, search-with-content only
    web_timeout_s: float = 20.0
    calendar_api_url: str = "https://www.googleapis.com/calendar/v3"
    calendar_id: str = "primary"  # the bot account's own calendar
    calendar_scope: str = "https://www.googleapis.com/auth/calendar.events"
    google_oauth_token_url: str = "https://oauth2.googleapis.com/token"
    google_oauth_auth_url: str = "https://accounts.google.com/o/oauth2/v2/auth"
    voice_agent_timeout_s: float = 30.0  # MCP -> voice agent meeting actions (browser clicks take a few s)
    live_tool_timeout_s: float = 40.0  # voice agent -> MCP tool call, as seen by Gemini Live
    cli_autostart_mcp: bool = True  # local `make meet-new/meet-join`: start the MCP server if none is running


class DetectorSettings(BaseModel):
    """Rule-based anomaly detector (no LLM). Rules themselves live in policies/detection_rules.yaml."""

    window_s: float = 300.0  # per-channel sliding window of logs + health samples
    max_events_per_channel: int = 2000
    tick_s: float = 2.0  # absence (heartbeat) rules are checked on this tick
    health_poll_s: float = 5.0  # backend polls the simulator's /health
    health_poll_enabled: bool = True
    correlate_s: float = 600.0  # a signal on a channel with an incident opened this recently joins that incident


class CorrelatorSettings(BaseModel):
    """T1 correlation and localisation (no model). Rules: policies/correlation_rules.yaml."""

    enabled: bool = True
    observe_s: float = 30.0  # the latest line per system within this window describes a path "now"
    episode_gap_s: float = 600.0  # a repeat after this long starts a new alarm episode
    topology_enabled: bool = True  # load the estate's topology (simulator /inventory/topology) into graph + cache
    topology_refresh_s: float = 60.0  # poll the inventory; the graph changes only on a new version


class AuthSettings(BaseModel):
    """Sign-in (backend miva_backend/auth): local accounts now, SSO (OIDC) provisioned for the organisation's IdP.
    Roles and permissions: policies/permissions.yaml. Secrets (AUTH_SECRET, SSO_CLIENT_SECRET) live in .env."""

    enabled: bool = True  # False only in tests: every request is the unverified console seat
    local_enabled: bool = True  # username + password accounts kept by MIVA (hashed with scrypt)
    store: Literal["auto", "neo4j", "memory"] = "auto"  # auto: Neo4j when the graph is up, else memory
    session_ttl_s: float = 8 * 3600
    cookie_name: str = "miva_session"
    cookie_secure: bool = False  # True behind HTTPS (cloud): the session cookie is then HTTPS-only
    # first start with no users: this admin is created. Change the password at first sign-in (the console asks).
    bootstrap_admin: bool = True
    bootstrap_username: str = "admin"
    bootstrap_password: str = "admin"
    login_max_failures: int = 5  # wrong passwords in a row before the account is locked for `lockout_s`
    lockout_s: float = 300.0
    ws_ticket_ttl_s: float = 60.0  # a voice / chat socket must be opened within this
    act_as_ttl_s: float = 60.0  # the voice agent's "on behalf of this user" assertion to the backend
    # paths open without a session (the simulator pushes logs without credentials in local dev)
    open_paths: list[str] = ["/healthz", "/ingest", "/ingest/batch"]
    # SSO (OIDC authorization code + PKCE): off until the organisation's IdP is configured
    sso_enabled: bool = False
    sso_label: str = "Sign in with SSO"
    sso_issuer: str = ""  # e.g. https://login.example.com/realms/miva (discovery: <issuer>/.well-known/...)
    sso_client_id: str = ""
    sso_redirect_url: str = "http://localhost:8000/auth/sso/callback"
    sso_scopes: str = "openid profile email"
    sso_groups_claim: str = "groups"
    sso_group_roles: dict[str, str] = {"MIVA-Admins": "admin", "MIVA-SRE": "sre", "MIVA-Operators": "operator"}
    ui_url: str = "http://localhost:5173"  # where the browser goes after an SSO sign-in


class TriageSettings(BaseModel):
    """Duplicate check (miva_backend/triage): is an alarm MIVA detected a new issue, or one already open?
    Exact repeats and the same T1 suspect are decided by code; otherwise the cross-encoder scores the open incidents
    in scope, and Jev is asked only in the uncertain band. Code decides from the scores (thresholds here)."""

    enabled: bool = True
    duplicate_at: float = 0.85  # cross-encoder score at or above: the same issue (ignored, attached to it)
    new_below: float = 0.30  # cross-encoder score at or below: a new issue (incident + ticket)
    jev_yes: float = 0.7  # Jev noul at or above: yes
    jev_no: float = 0.3  # Jev noul at or below: no (in between: unsettled -> ask the SRE)
    jev_timeout_s: float = 8.0
    ask_default_high_s: float = 90.0  # ambiguous, on air / SEV1-2: open the new incident after this (no 2nd bridge)
    ask_default_low_s: float = 300.0  # ambiguous, otherwise: attach to the open incident after this
    fold_s: float = 300.0  # repeat duplicates of the same incident within this fold into one notice
    severity_wait_s: float = 15.0  # a new incident's ticket waits this long for its severity (ticket priority)
    keep_notices: int = 200


class WatcherSettings(BaseModel):
    """The incident watcher (miva_backend/watcher): always running, one leader, over every open incident."""

    enabled: bool = True
    interval_s: float = 10.0  # one pass over every open incident
    healthy_hold_s: float = 60.0  # healthy this long -> mitigated
    flap_window_s: float = 900.0  # unhealthy again within this long of mitigation -> relapse (same incident)
    approval_escalate_s: float = 180.0  # an approval waiting longer is escalated (page + console notice)
    ticket_sync_s: float = 60.0  # how often the ticket's status is read from the ticket system
    leader_ttl_s: float = 30.0  # the leader lock (Redis) expires if the leader dies


class StateSettings(BaseModel):
    """Incident state: Redis for fast shared access, Neo4j for the durable history (written through, graph first)."""

    backend: Literal["redis", "memory"] = "redis"  # memory = single process, tests and offline dev
    redis_url: str = "redis://localhost:6379/0"
    key_prefix: str = "miva"
    open_ttl_s: int = 6 * 3600  # an incident stays "open" for merging repeat signals this long
    timeline_max: int = 500
    # neo4j: every incident's history in the graph (needs NEO4J_PASSWORD); memory: tests / one process; none: off
    history: Literal["neo4j", "memory", "none"] = "neo4j"
    history_retry_s: float = 5.0  # the graph was down: queued writes are replayed this often
    recover_on_start: bool = True  # refill Redis with the graph's open incidents when Redis lost them


class AgentSettings(BaseModel):
    """Incident agents run in parallel under the controller; each has its own time budget."""

    alert_timeout_s: float = 5.0
    meeting_timeout_s: float = 60.0
    caller_timeout_s: float = 30.0  # caller_agent: hand the call to the caller agent (it rings on its own)
    troubleshooting_timeout_s: float = 90.0
    evidence_log_lines: int = 60  # recent channel logs given to the troubleshooting agent
    knowledge_top_k: int = 3  # local retrieval (no Neo4j): runbooks kept per document search
    past_incidents_top_k: int = 3  # local retrieval (no Neo4j): past incidents kept
    max_doc_searches: int = 2  # document searches the troubleshooting agent may make per plan (enforced in code)
    doc_images_to_model: int = 3  # document images (raw) shown to the troubleshooting model, besides descriptions
    join_bridge: bool = True  # meeting manager asks the voice agent to join the new bridge
    knowledge_dir: Path = REPO_ROOT / "apps" / "backend" / "miva_backend" / "rag" / "seed"
    # learning loop: bridge transcript -> summarizer -> SRE review -> closed incident -> incident knowledge
    summarizer_timeout_s: float = 90.0
    transcript_max_chars: int = 40_000  # transcript text given to the summarizer (start and end kept)
    incident_memory: Literal["jsonl", "memory"] = "jsonl"  # RAG later; jsonl = local file, survives restarts
    incident_memory_path: Path = RUNTIME_DIR / "knowledge" / "incidents.jsonl"
    # remediation: troubleshooting plan -> executor runs it step by step via MCP (agent "executor") -> re-plan
    execute_plans: bool = True  # the controller hands a ready plan to the executor (per severity.yaml `execute`)
    executor_timeout_s: float = 1200.0  # whole run, approvals included (each action waits for a person)
    approval_wait_s: float = 330.0  # the longest the executor waits for one Approve / Reject (token TTL wins)
    max_replans: int = 1  # times the executor may hand back to the troubleshooting agent per incident flow
    max_resumes: int = 3  # times a person may have MIVA ask again for a step whose approval expired / was rejected
    step_output_chars: int = 600  # tool output kept per step (shared state + the step check)


class ActivitySettings(BaseModel):
    """The SRE console's live MIVA activity (WS /activity/stream): what each agent does, per incident."""

    keep: int = 500  # newest items kept (Redis list / memory)
    per_incident: int = 300  # newest items kept for each incident (its "earlier steps" on the console)
    backlog: int = 60  # items sent first when a console connects


class HandoffSettings(BaseModel):
    """Handoff router (Jev): which MIVA agent a console request goes to. Probabilities as for severity."""

    yes: float = 0.7  # Noul above this reads as yes
    no: float = 0.3  # below this as no; in between is unsettled (keyword rules decide)
    triage_wait_s: float = 8.0  # SRE report: wait this long for Jev's severity before answering


class TicketingSettings(BaseModel):
    """Which ticket system the MCP server's ticket tools talk to, and how the backend's ticket desk dedupes."""

    system: Literal["simulated", "jira", "servicenow"] = "simulated"
    simulated_path: Path = RUNTIME_DIR / "tickets" / "tickets.jsonl"  # simulated store; survives restarts
    timeout_s: float = 15.0
    # Jira Cloud (REST v3). URL and user are config; JIRA_API_TOKEN lives in .env.
    jira_url: str | None = None  # e.g. https://<your-site>.atlassian.net
    jira_project_key: str = "OPS"
    jira_issue_type: str = "Task"
    jira_email: str | None = None
    jira_channel_label_prefix: str = "miva-channel-"  # the channel is stored as a label: miva-channel-CH-04
    # ServiceNow (Table API). URL and user are config; SERVICENOW_PASSWORD lives in .env.
    servicenow_url: str | None = None  # e.g. https://<your-instance>.service-now.com
    servicenow_user: str | None = None
    servicenow_table: str = "incident"
    # Duplicate check (backend ticket desk): an open ticket on the same channel scoring at least this is the
    # same issue (no new ticket). "cross_encoder" needs the optional `matcher` extra; otherwise "lexical".
    matcher: Literal["cross_encoder", "lexical"] = "cross_encoder"
    match_threshold: float = 0.6  # cross-encoder STS score, 0..1
    lexical_match_threshold: float = 0.5  # fallback matcher (token overlap), 0..1


class OperatorSettings(BaseModel):
    """Operator desk (backend /operator/*) and the console voice session (voice agent WS /voice)."""

    triage_wait_s: float = 8.0  # a report waits this long for severity before the ticket is raised without it
    bridge_wait_s: float = 20.0  # a console bridge request waits this long for the real outcome (< desk_timeout_s)
    page_dedupe_s: float = 600.0  # one on-call page per channel in this window
    logs_default_minutes: float = 10.0
    logs_max_lines: int = 60
    context_timeout_s: float = 1.5  # voice agent -> backend /operator/voice-context
    desk_timeout_s: float = 30.0  # MCP operator tools -> backend /operator/*
    session_ttl_s: float = 1800.0  # a console's ticket form survives mic off / on for this long
    # The SRE console seat's role for approvals until console seats sign in (must be in policies/roles.yaml).
    sre_console_role: str = "playout_sre"
    # The operator wall follows the (simulated) multiviewer at `simulator_url` (GET /multiviewer + WS stream).
    multiviewer_enabled: bool = True


class KnowledgeSettings(BaseModel):
    """Knowledge ingestion (apps/ingestion) into Neo4j: graph + the four vector collections. Password: .env only."""

    store: Literal["neo4j", "memory"] = "neo4j"  # memory = tests, dry runs
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_database: str = "neo4j"
    neo4j_timeout_s: float = 30.0
    embedding_dim: int = 768  # gemini-embedding-2: 128-3072, 768 recommended (auto-normalised below 3072)
    embed_batch_size: int = 16  # texts per embed_content call (each wrapped in its own Content)
    embed_concurrency: int = 2
    # past incidents: recursive chunking of short_description + description only
    recursive_chunk_chars: int = 800
    recursive_overlap_chars: int = 120
    # documents: semantic chunking of the text (breaks where adjacent sentence groups drift apart)
    semantic_breakpoint_percentile: float = 90.0
    semantic_buffer: int = 1  # sentences on each side folded into a sentence's embedding
    semantic_min_chars: int = 200
    semantic_max_chars: int = 1600
    table_rows_per_chunk: int = 15  # big tables are embedded in row groups, header repeated
    table_max_cell_chars: int = 200
    describe_images: bool = True  # images -> Gemini description -> image_descriptions collection
    describe_concurrency: int = 3
    image_min_px: int = 64  # smaller images (icons, bullets) are ignored
    image_max_bytes: int = 4_000_000  # bigger raw images are stored downscaled
    docs_root: Path = REPO_ROOT / "apps" / "ingestion" / "seed" / "documents"  # the API only reads under here
    eval_test_fraction: float = 0.2  # share of sources labelled eval_split=test (stable hash of the source id)
    pipeline_version: str = "1"
    # the service, and the backend's learning loop calling it
    ingestion_url: str = "http://localhost:8030"
    ingest_on_close: bool = True  # backend: a closed, reviewed incident is sent to ingestion
    request_timeout_s: float = 30.0
    # access levels (policies/knowledge_access.yaml): a document's front matter `access_level` wins, else its type's
    incident_access_level: str = "operations"
    default_access_levels: dict[str, str] = {
        "org": "general",
        "handbook": "operations",
        "guide": "operations",
        "policy": "operations",
        "runbook": "engineering",
        "vendor_manual": "engineering",
        "incident_report": "engineering",
        "other": "operations",
    }
    # retrieval (backend rag/): vector top-`candidates` -> cross-encoder rerank -> top-`k` above the floor
    retrieval: Literal["neo4j", "local"] = "neo4j"  # local = runbook files + incident memory (no Neo4j configured)
    incident_candidates: int = 10
    incident_k: int = 5
    document_candidates: int = 10
    document_k: int = 5
    overfetch: int = 4  # the vector index returns candidates x overfetch, then the access filter, then candidates
    reranker: Literal["cross_encoder", "lexical"] = "cross_encoder"  # cross_encoder needs the `matcher` extra
    rerank_min_score: float = 0.30  # cross-encoder relevance (sigmoid) a document must reach to count
    rerank_incident_min_score: float = 0.15  # past incidents: a looser floor (the work notes help the agent anyway)
    lexical_min_score: float = 0.20  # the lexical fallback's floor (token overlap)
    search_timeout_s: float = 20.0
    max_section_images: int = 3  # images / tables attached per document hit (from the matched sections)
    max_section_tables: int = 3
    table_markdown_chars: int = 3000
    image_data_max_bytes: int = 1_500_000  # bigger images go to the model as their description only


class CallerSettings(BaseModel):
    """Caller agent (apps/caller-agent, :8040): MIVA phones the on-call person when an incident pages
    (policies/severity.yaml `page`: SEV1 / SEV2). Numbers: policies/phone_directory.yaml (gitignored; template
    phone_directory.example.yaml). Twilio account: TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN in .env."""

    # MCP `phone_call` -> the caller agent service. False: the MCP server only logs the call (simulated).
    enabled: bool = False
    provider: Literal["simulated", "twilio"] = "twilio"  # the caller agent's telephony (twilio needs the .env keys)
    directory_file: Path = REPO_ROOT / "policies" / "phone_directory.yaml"
    twilio_api_url: str = "https://api.twilio.com/2010-04-01"
    # HTTPS base Twilio can reach (a tunnel locally, the Cloud Run URL deployed) for call-status and keypad
    # webhooks. None: the call speaks the brief only (no "press 1"), and its status is polled from Twilio.
    public_url: str | None = None
    voice: str = "Polly.Amy"  # Twilio <Say> voice
    language: str = "en-GB"
    say_times: int = 2  # the brief is spoken this many times (people pick up mid-sentence)
    ring_timeout_s: int = 30  # ring this long before trying the next person
    max_call_s: int = 180  # Twilio hangs up after this (TimeLimit)
    keypad_wait_s: int = 8  # after the brief, wait this long for "press 1"
    status_poll_s: float = 3.0  # no webhooks: poll the call's status this often
    dedupe_s: float = 900.0  # one call request per incident in this window (a repeat is reported, not placed)
    max_requests_per_incident: int = 3
    request_timeout_s: float = 15.0  # MCP -> caller agent, caller agent -> Twilio / backend


class PhoneEdgeSettings(BaseModel):
    """miva_phone (apps/phone-edge, :8050): runs on the Linux phone edge (the Debian VM with the Bluetooth dongle)
    and drives the paired phone: dial over HFP (PipeWire Telephony), contacts and call history over PBAP (obexd),
    connect / disconnect over BlueZ. Bearer PHONE_EDGE_TOKEN (.env on both machines)."""

    bind_host: str = "0.0.0.0"  # the VM's host-only network; every route but /healthz needs the token
    port: int = 8050
    data_dir: Path = Path.home() / ".local" / "share" / "miva_phone"  # contacts cache (owner-only)
    phone_name: str | None = None  # which paired phone; None = the paired phone that is a hands-free gateway
    dial_wait_s: float = 8.0  # after Dial, wait this long for the call to appear
    connect_wait_s: float = 20.0  # after Connect, wait this long for the phone's telephony to come up
    pbap_timeout_s: float = 60.0  # one phonebook / call-history pull (the first one waits for the phone's prompt)
    dbus_timeout_s: float = 15.0  # one D-Bus call
    dial_min_interval_s: float = 5.0  # two dials at least this far apart
    action_settle_s: float = 0.6  # after answer / hang up / hold, wait this long before reporting the calls
    hangup_wait_s: float = 3.0  # after a hang up, report the calls once the phone has dropped the call (at most this)
    # events publisher (miva_contracts.events): D-Bus signals wake the watcher; it also polls as a safety net
    events_enabled: bool = True
    events_poll_s: float = 2.0
    events_replay: int = 1000  # recent events kept in memory (GET /events/recent, SSE replay by Last-Event-ID)
    events_subscriber_queue: int = 256  # a live-stream client this far behind is disconnected (it can replay)
    events_keepalive_s: float = 15.0  # SSE comment line when quiet, so proxies keep the stream open
    outbox_max_bytes: int = 20 * 1024 * 1024  # Kafka outbox: one JSONL file per topic, rotated at this size
    outbox_keep: int = 5  # rotated outbox files kept per topic
    history_limit: int = 50  # call-history entries pulled at most
    contacts_refresh_every_s: float = 6 * 3600  # the contacts cache is pulled from the phone again this often (0: off)
    # Kafka relay: the outbox's records produced to Kafka (KafkaSettings) from the VM; None = outbox only
    kafka_bootstrap: str | None = "192.168.64.1:9094"  # the Mac's UTM address: compose Kafka's EDGE listener
    relay_batch: int = 200  # records produced per round
    relay_pending_max: int = 10_000  # records held in memory for the relay; beyond this it re-reads the outbox
    relay_backoff_max_s: float = 30.0  # Kafka unreachable: retry after 1, 2, 4 ... up to this many seconds
    # MIVA's side: the MCP server's miva-phone-mcp tools -> the edge (phone_edge_url, bearer PHONE_EDGE_TOKEN).
    # A dial waits dial_wait_s and a phonebook pull up to pbap_timeout_s on the edge, so this is longer than both.
    client_timeout_s: float = 75.0
    # Call audio (miva_phone.audio, systemd miva-phone-audio on the VM): every call's audio is wired by WirePlumber
    # (deploy/wireplumber/) into two virtual devices; this client streams them to MIVA's miva-wss over a WebSocket.
    audio_enabled: bool = True
    audio_ws_url: str = "ws://192.168.64.1:8070/phone/call-audio"  # miva-wss (compose, the Mac's UTM address)
    audio_edge_url: str = "http://127.0.0.1:8050"  # this VM's miva_phone: its live call events start / stop streams
    audio_in_node: str = "miva_in"  # virtual speaker: each call's bluez_input (the caller's voice) plays into it
    audio_out_node: str = "miva_out"  # virtual mic: MIVA's voice is played into it; each call's bluez_output records it
    audio_backoff_max_s: float = 10.0  # miva-wss unreachable during a call: retry after 0.5, 1, 2 ... up to this


class PhoneAudioSettings(BaseModel):
    """miva-wss (apps/voice-agent `miva_voice.phone`, its own container, :8070): the phone edge's call audio arrives
    here over a WebSocket (bearer PHONE_AUDIO_TOKEN, wire models miva_contracts.call_audio) and goes to a call agent.
    `live` (default since 2026-12-09, owner's OK): MIVA's caller agent on Gemini Live (gemini_live_model, paid), with
    its own MCP endpoint (agent phone_caller). `sample` plays a fixed recording and measures what it hears (no
    model)."""

    bind_host: str = "0.0.0.0"
    port: int = 8070
    agent: Literal["sample", "live"] = "live"
    # ---- which voice model talks on calls: change ONE word to swap them ----
    voice: Literal["gemini", "openai"] = "gemini"
    # used when `voice` cannot start a call (connect fails, quota); at the start of a call only
    voice_fallback: Literal["gemini", "openai", "none"] = "openai"
    # gemini: MIVA's own turn-taking (miva-turn: Silero VAD + Smart Turn v3, impatience in code), Gemini's VAD off.
    gemini_model: str = "gemini-4-live"
    # openai: OpenAI Realtime with its own semantic VAD and turn detection (miva-turn and the impatience rule are
    # bypassed). Model / voice: https://developers.openai.com/api/docs/guides/realtime-conversations
    openai_model: str = "gpt-realtime-2.1"
    openai_voice: str = "marin"
    openai_eagerness: Literal["auto", "low", "medium", "high"] = "auto"
    openai_rate: int = 24_000  # OpenAI Realtime audio in and out: PCM16 mono at this rate
    openai_transcribe_model: str = "gpt-live-transcribe"  # the caller's words, live (console + call summary)
    openai_noise_reduction: Literal["near_field", "far_field"] = "near_field"  # a phone held to the ear
    turn_url: str = "ws://miva-turn:8080/turn"  # miva-turn (compose); unreachable -> Gemini's own VAD for that call
    wss_url: str = "http://localhost:8070"  # how the MCP server and the backend reach miva-wss (HTTP side)
    owner_name: str = "Jemuel"  # whose phone MIVA answers / calls for: "Hi, this is MIVA, <owner>'s assistant"
    # MIVA answers incoming calls (tool answer_incoming_call, agent phone_caller). Only the DEFAULT: the owner flips it
    # at run time (SRE console phone controls / set_auto_answer), kept in Redis; off = calls are left ringing.
    auto_answer: bool = True
    answer_after_s: float = 1.5  # let it ring this long first
    greet_delay_s: float = 1.0  # incoming: after the call connects, wait this long, then the greeting
    # Silence check, in code: no caller voice for silence_prompt_s while MIVA is quiet -> "Am I audible?"; nothing
    # for silence_recheck_s -> again; nothing for silence_final_s -> MIVA ends the call. Any voice resets it.
    silence_prompt_s: float = 7.0
    silence_recheck_s: float = 3.0
    silence_final_s: float = 10.0
    speech_dbfs: float = -42.0  # a 20 ms frame louder than this counts as the caller's voice
    # Impatience (gemini voice, from miva-turn's events): the caller says short complete bursts ("hello?", "hello?")
    # and MIVA has said nothing since: after `impatient_bursts` such bursts (each <= burst_max_ms, within
    # burst_window_s) MIVA cuts in ("Hello, am I audible?") and carries on. While it cuts in, a caller's new speech is
    # not treated as a barge-in for barge_mute_s, so MIVA's words get through.
    impatient_bursts: int = 2
    burst_max_ms: int = 1500
    burst_window_s: float = 10.0
    barge_mute_s: float = 2.5
    # Without miva-turn (unreachable): Gemini's own VAD, and MIVA cuts in after talk_over_s of unanswered talking.
    talk_over_s: float = 3.0
    # Ending the call: when MIVA calls end_call, the hang-up waits until MIVA's queued voice has played out
    # (+ end_tail_s for the line's buffer) and no new MIVA audio for end_quiet_s, so its goodbye is never cut
    # off. end_max_wait_s caps the wait. While it ends, the caller's voice does not cut MIVA's goodbye.
    end_tail_s: float = 1.0
    end_quiet_s: float = 1.2
    end_max_wait_s: float = 15.0
    # The owner answers Take: MIVA tells the caller and holds the line with them (never ending it) until the owner
    # takes the call on the phone (the edge then closes the call's audio). Not picked up within owner_pickup_s:
    # MIVA apologises and offers to take a message.
    owner_pickup_s: float = 45.0
    # Call cues (miva_voice.phone.cues): a known recording in the caller's audio (an IVR prompt) -> press a key and,
    # optionally, switch the voice to another (local) prompt. Rules and recordings are local, never committed:
    # template policies/call_cues.example.yaml. No rules file = no cues.
    cues_file: Path = REPO_ROOT / "policies" / "call_cues.local.yaml"
    cues_dir: Path = REPO_ROOT / ".miva" / "phone-audio" / "cues"
    # Test calls: record each call's audio (caller 16 kHz + MIVA 24 kHz WAVs, owner-only) for tuning turn-taking.
    record_calls: bool = False
    record_dir: Path = REPO_ROOT / ".miva" / "phone-audio" / "recordings"
    sim_target: str = "http://miva-wss:8080"  # the phone simulator (compose profile `sim`) calls this miva-wss
    # Gemini Live's turn-taking on a phone line: noise and echo must not count as the caller starting to speak
    # (start sensitivity low); a short pause ends their turn (end sensitivity high, silence_ms).
    vad_start_sensitivity: Literal["low", "high"] = "low"
    vad_end_sensitivity: Literal["low", "high"] = "high"
    vad_silence_ms: int = 500
    vad_prefix_ms: int = 200
    brief_ttl_s: float = 300.0  # a dial's brief waits this long for its call to connect
    memory_keep: int = 3  # past-call summaries kept per number (Redis), newest first
    memory_ttl_days: int = 365
    report_every_s: float = 0.3  # live transcript batches to the backend (SRE console)
    in_rate: int = 16_000  # phone -> MIVA: 16 kHz mono s16le (Gemini Live input); PipeWire converts from 8 kHz CVSD
    out_rate: int = 24_000  # MIVA -> phone: 24 kHz mono s16le (Gemini Live output); PipeWire converts to 8 kHz
    frame_ms: int = 20
    max_call_s: float = 900.0  # a call's audio session is closed after this long, whatever happens
    prompt: str = "phone_call"  # live agent: miva_voice/prompts/phone_call.md
    sample_file: Path | None = None  # sample agent: a mono s16 WAV (any rate: resampled to out_rate)
    sample_delay_s: float = 3.0  # after the call's audio connects
    sample_repeat: int = 2
    sample_gap_s: float = 2.0


class TurnSettings(BaseModel):
    """miva-turn (apps/turn-service, its own container): the caller's audio -> Silero VAD (speech) -> Smart Turn v3
    (is their turn over) -> TurnEvents to miva-wss. CPU (onnxruntime); both models are small. Used only when
    phone_audio.voice = "gemini"."""

    bind_host: str = "0.0.0.0"
    port: int = 8080
    model_dir: Path = Path("/models")  # silero_vad.onnx, smart-turn-v3.2-cpu.onnx (fetched + checked at build)
    vad_threshold: float = 0.5  # Silero: a 32 ms chunk above this is speech
    vad_neg_threshold: float = 0.35  # ... and below this is silence (hysteresis)
    min_speech_ms: int = 96  # this much speech before speech_start (3 chunks): a click is not a caller
    end_silence_ms: int = 256  # this much silence ends a stretch of speech -> Smart Turn decides
    turn_threshold: float = 0.5  # Smart Turn: probability the turn is complete
    hold_max_ms: int = 1500  # Smart Turn said "not done": end the turn anyway after this much more silence
    turn_window_s: float = 8.0  # the last this-many seconds go to Smart Turn (its trained window)


class KafkaSettings(BaseModel):
    """Kafka (docker-compose `kafka`, KRaft, one node). Three listeners: INTERNAL kafka:9092 for containers,
    HOST localhost:29092 for processes on the Mac, EDGE 192.168.64.1:9094 for the phone edge VM. Topics (names in
    miva_contracts.events) are created when missing by the phone events listener (phone_events/topics.py)."""

    bootstrap_servers: str = "localhost:29092"  # compose containers: KAFKA__BOOTSTRAP_SERVERS=kafka:9092
    client_id: str = "miva"
    request_timeout_ms: int = 15_000
    create_topics: bool = True  # False where topics are managed elsewhere (Terraform) and clients may not create
    partitions: int = 3
    replication_factor: int = 1  # 3 on a real cluster
    retention_ms: int = 7 * 24 * 3600 * 1000  # events carry phone numbers: 7 days, then gone


class PhoneListenerSettings(BaseModel):
    """The phone events listener (backend `miva_backend.phone_events`, its own container): the edge's live stream
    (direct, low latency) and the Kafka topic (every event), the same event dropped the second time by its id,
    gaps in `seq` spotted. What it hears goes to Redis; the backend serves it to the SRE console."""

    bind_host: str = "0.0.0.0"
    port: int = 8060  # /healthz (compose maps 8060 -> the container's 8080)
    direct_enabled: bool = True
    kafka_enabled: bool = True
    consumer_group: str = "miva-phone-listener"
    keep: int = 500  # newest events kept in Redis
    backlog: int = 100  # events sent first when a console connects
    dedup_ttl_s: int = 7 * 24 * 3600  # an event id is remembered this long (Kafka retention)
    gap_grace_s: float = 30.0  # a missing seq not filled by either lane in this time counts as lost
    heartbeat_s: float = 5.0  # the listener's status is written this often
    reconnect_max_s: float = 30.0  # a lane that is down retries after 1, 2, 4 ... up to this many seconds


class ContextSettings(BaseModel):
    """Context engine (backend POST /context/pack): the live picture kept ready for the user-facing agents, and how
    much of it one reply may carry. Which sections each audience gets: policies/context_profiles.yaml."""

    refresh_s: float = 2.0  # the live picture is rebuilt this often in the background (and on console events)
    max_age_s: float = 5.0  # a pack never uses a picture older than this (rebuilt inline instead)
    list_limit: int = 25  # rows per list section (incidents, approvals, notices, activity)
    timeout_s: float = 2.0  # voice agent: wait this long for a pack, then answer from what the console showed


class ChatSettings(BaseModel):
    """Console chat (voice agent WS /chat) and its conversations (backend /conversations, compaction_agent)."""

    compaction_interval_s: float = 1200.0  # compaction_agent folds older turns of open conversations every 20 min
    keep_recent_turns: int = 8  # turns kept word for word after a compaction; older ones live in the summary
    compact_min_turns: int = 4  # fewer foldable turns than this: wait for the next round
    idle_close_s: float = 7200.0  # an open conversation untouched this long is closed (compacted + described)
    compaction_max_chars: int = 40_000  # transcript sent to the compaction agent per run (start and end kept)
    summary_max_chars: int = 4000
    description_max_chars: int = 200
    title_max_chars: int = 60
    history_turns: int = 40  # turns shown when a conversation is opened again
    list_limit: int = 50
    max_tool_steps: int = 6  # model <-> tool round trips per chat reply
    partial_every_s: float = 0.05  # the reply streams to the browser as it is written, at most this often
    # OpenAI chat model reasoning with tools: GPT-6 models (gpt-6-luna, the chat's primary) call tools over chat
    # completions only with reasoning off ("none"); "low" suits the GPT-5 family (gpt-5-nano)
    openai_reasoning_effort: str = "none"
    reply_timeout_s: float = 90.0
    context_timeout_s: float = 5.0  # voice agent -> backend /conversations


Provider = Literal["gemini", "openai"]


class ModelChoice(BaseModel):
    """One model at one provider. `provider` decides which client llm.py builds: "gemini" (google-genai / LangChain
    Gemini, GOOGLE_API_KEY or Vertex) or "openai" (OpenAI API, OPENAI_API_KEY)."""

    provider: Provider
    model: str


class AgentModel(BaseModel):
    """An agent's model, and the model it falls back to when the primary refuses (quota / rate limit, an outage,
    no key). `fallback: null` = no fallback: the agent degrades to its deterministic path instead."""

    primary: ModelChoice
    fallback: ModelChoice | None = None


# OpenAI models, chosen on price (standard tier, per 1M tokens, developers.openai.com/api/docs/pricing, 2026-12):
#   gpt-5-nano  $0.05 in / $0.40 out  (the Gemini agents' fallback; gpt-5.4-nano is $0.20 / $1.25)
#   gpt-6-luna  $0.10 in / $0.50 out  (console chat + troubleshooting primary; gpt-5.6-luna is $0.20 / $1.20)
def _gemini(model: str, fallback: str | None = "gpt-5-nano") -> AgentModel:
    return AgentModel(
        primary=ModelChoice(provider="gemini", model=model),
        fallback=ModelChoice(provider="openai", model=fallback) if fallback else None,
    )


def _openai(model: str, fallback: str | None = "gemini-3.8-flash") -> AgentModel:
    return AgentModel(
        primary=ModelChoice(provider="openai", model=model),
        fallback=ModelChoice(provider="gemini", model=fallback) if fallback else None,
    )


class AgentModels(BaseModel):
    """Every text agent's model: change an agent's model (or provider) here, or per deployment with an env var,
    e.g. MODELS__EXECUTOR__PRIMARY__MODEL=... / MODELS__EXECUTOR__PRIMARY__PROVIDER=openai.
    Gemini first (CLAUDE.md rule 1) with OpenAI as the fallback when Gemini refuses, except the console chat and the
    troubleshooting agent: OpenAI first (gpt-6-luna), Gemini as their fallback. Verify IDs before changing:
    https://ai.google.dev/gemini-api/docs/models and https://developers.openai.com/api/docs/models
    Gemini-only parts (Live voice, transcription, embeddings, screen and image reading) keep their gemini_* fields."""

    # severity fallback when Jev is unsettled or down
    severity: AgentModel = Field(default_factory=lambda: _gemini("gemini-3.8-flash"))
    # router fallback when Jev can't settle the fault domain (owning team)
    router: AgentModel = Field(default_factory=lambda: _gemini("gemini-3.8-flash"))
    # meeting manager: bridge title + brief
    meeting: AgentModel = Field(default_factory=lambda: _gemini("gemini-3.5-flash-lite"))
    # troubleshooting agent: evidence + RAG -> plan (OpenAI first, Gemini fallback)
    troubleshooting: AgentModel = Field(default_factory=lambda: _openai("gpt-6-luna"))
    # executor: small, fast, follows the plan
    executor: AgentModel = Field(default_factory=lambda: _gemini("gemini-3.5-flash-lite"))
    # summarizer: bridge transcript -> incident summary
    summarizer: AgentModel = Field(default_factory=lambda: _gemini("gemini-3.5-flash-lite"))
    # drafts detector rule changes from chat / voice
    rule_editor: AgentModel = Field(default_factory=lambda: _gemini("gemini-3.8-flash"))
    # compaction agent: chat turns -> summary + description
    compaction: AgentModel = Field(default_factory=lambda: _gemini("gemini-3.5-flash-lite"))
    # scribe: reviews, runbooks, rules
    scribe: AgentModel = Field(default_factory=lambda: _gemini("gemini-3.8-flash"))
    # console chat (operator / SRE): text, with the console's tools (OpenAI first, Gemini fallback)
    chat: AgentModel = Field(default_factory=lambda: _openai("gpt-6-luna"))
    # phone calls: a finished call's transcript -> a short summary MIVA remembers for that number
    call_summary: AgentModel = Field(default_factory=lambda: _gemini("gemini-3.5-flash-lite"))

    def for_role(self, role: str) -> AgentModel:
        m = getattr(self, role, None)
        if not isinstance(m, AgentModel):
            raise KeyError(f"no model configured for agent {role!r} (miva_config AgentModels)")
        return m


class LlmSettings(BaseModel):
    """Cost and latency caps for every backend Gemini call (LangChain defaults are 6 silent retries, no timeout,
    unlimited thinking: one slow call took 3 minutes in the first live eval)."""

    max_retries: int = 2
    timeout_s: float = 60.0
    max_output_tokens: int = 4096
    # Requests per minute per model, paced in process (0 = unpaced). The Gemini API free tier allows 15 per model;
    # raise this on a paid key. A 429 is retried once after the delay Google asks for (at most rate_limit_wait_s).
    requests_per_minute: int = 14
    rate_limit_wait_s: float = 65.0
    # After the primary model refuses for quota, the fallback answers and the primary rests this long at most (or
    # less, if Google says when to retry): a used-up daily quota is not asked again on every call.
    fallback_cooldown_s: float = 900.0
    # Thinking tokens are billed: cap them per role. 0 = as little as the model allows (thinking_level "minimal":
    # models such as gemini-3.5-flash-lite reject a budget of 0).
    thinking_budget: dict[str, int] = Field(
        default_factory=lambda: {
            "severity": 512,
            "router": 512,
            "scribe": 1024,
            "meeting": 0,
            "troubleshooting": 1024,
            "rule_editor": 512,
            "summarizer": 0,
            "compaction": 0,
            "chat": 512,
            "executor": 0,
        }
    )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env", env_file_encoding="utf-8", extra="ignore", env_nested_delimiter="__"
    )

    # ---------------------------------------------------------------- Google Cloud
    google_cloud_project: str = "your-project-id"  # TODO: set your GCP project ID
    google_cloud_location: str = "us-central1"
    # Local Mac: Gemini Developer API with GOOGLE_API_KEY. Cloud Run sets GOOGLE_GENAI_USE_VERTEXAI=true (ADC).
    google_genai_use_vertexai: bool = False

    # ---------------------------------------------------------------- Gemini-only models
    # The text agents' models (Gemini first, OpenAI fallback) are in `models` (AgentModels) below.
    # Verify against https://ai.google.dev/gemini-api/docs/models (and Vertex availability) before changing.
    gemini_live_model: str = "gemini-4-live"  # voice agent (Meet bridge + console voice): same model as phone calls
    # One fixed prebuilt voice for every Live session (Meet, console, phone calls). Unset, Gemini picks per session
    # and MIVA's voice could change mid-meeting. Zephyr is Gemini's default, so phone calls sound as before.
    gemini_live_voice: str = "Zephyr"
    gemini_embedding_model: str = "gemini-embedding-2"  # multimodal RAG (text + images)
    gemini_transcribe_live_model: str = "gemini-3.5-transcribe-live"  # always-on listener (no diarization)
    gemini_transcribe_model: str = "gemini-3.5-transcribe"  # post-call file transcription + diarization
    gemini_screen_model: str = "gemini-3.8-flash"  # reads a shared-screen keyframe into text for Meet chat
    gemini_image_description_model: str = "gemini-3.8-flash"  # ingestion: document image -> text for its collection
    # Local cross-encoder (no network at run time) scoring "same issue?" for duplicate tickets (ticketing.matcher)
    ticket_matcher_model: str = "cross-encoder/stsb-distilroberta-base"
    # Local cross-encoder (no network at run time) reranking retrieved chunks for a query (knowledge.reranker)
    rerank_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"

    # ---------------------------------------------------------------- Jev (TypeSafe)
    typesafe_api_base: str = "https://api.typesafe.ai"
    jev_model: str = "jev-1.14.0"  # pinned (alias "jev-latest" moves); check docs.typesafe.ai/go/models
    jev_timeout_s: float = 8.0
    jev_yes: float = 0.7  # Noul above this reads as yes
    jev_no: float = 0.3  # below this as no; in between is "unsettled" (Gemini fallback, then human review)
    # router: Jev's top fault domain must reach this probability (and its companion noul jev_yes) to settle the
    # owning team; below it the Gemini fallback, then routing.yaml's fallback_team (needs review)
    routing_min_probability: float = 0.6
    jev_min_confidence: float = 0.75  # router (Choice): below this -> Gemini fallback, then human

    # ---------------------------------------------------------------- Safety (enforced in the MCP server)
    agent_actions_enabled: bool = True  # kill switch default
    approval_token_ttl_seconds: int = 300  # a person approves on a console, often while talking on the bridge
    max_actions_per_incident: int = 10
    policy_dir: Path = REPO_ROOT / "policies"
    # The untracked real-people file (people.py). None = people.local.yaml next to people.yaml; GKE points it at the
    # mounted secret file (its secrets driver cannot place a file inside the image's policies folder).
    people_local_file: Path | None = None

    # ---------------------------------------------------------------- Component wiring (local defaults)
    backend_url: str = "http://localhost:8000"
    voice_agent_url: str = "http://localhost:8010"
    mcp_url: str = "http://localhost:8020"
    simulator_url: str = "http://localhost:8001"
    caller_agent_url: str = "http://localhost:8040"
    phone_edge_url: str = "http://192.168.64.2:8050"  # miva_phone on the Debian VM (UTM host-only network)
    mcp_host: str = "127.0.0.1"  # MCP DNS-rebinding guard; 0.0.0.0 in containers
    # More Host headers the guard accepts (on top of localhost): MIVA's containers (miva-wss) reach the MCP server on
    # the Mac by this name. It resolves only inside Docker, so a web page can never point a browser at it.
    mcp_allowed_hosts: list[str] = Field(default_factory=lambda: ["host.docker.internal:*"])
    # Browser origins of the consoles (apps/ui) allowed to call the backend directly (CORS), e.g. /conversations
    ui_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://localhost:5174",
            "http://127.0.0.1:5173",
            "http://127.0.0.1:5174",
        ]
    )

    # ---------------------------------------------------------------- Groups
    models: AgentModels = Field(default_factory=AgentModels)  # every text agent's model + fallback
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    tracing: TracingSettings = Field(default_factory=TracingSettings)
    meet: MeetSettings = Field(default_factory=MeetSettings)
    audio: AudioSettings = Field(default_factory=AudioSettings)
    keyframes: KeyframeSettings = Field(default_factory=KeyframeSettings)
    conversation: ConversationSettings = Field(default_factory=ConversationSettings)
    tools: ToolSettings = Field(default_factory=ToolSettings)
    detector: DetectorSettings = Field(default_factory=DetectorSettings)
    correlator: CorrelatorSettings = Field(default_factory=CorrelatorSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    triage: TriageSettings = Field(default_factory=TriageSettings)
    watcher: WatcherSettings = Field(default_factory=WatcherSettings)
    state: StateSettings = Field(default_factory=StateSettings)
    ticketing: TicketingSettings = Field(default_factory=TicketingSettings)
    operator: OperatorSettings = Field(default_factory=OperatorSettings)
    chat: ChatSettings = Field(default_factory=ChatSettings)
    context: ContextSettings = Field(default_factory=ContextSettings)
    caller: CallerSettings = Field(default_factory=CallerSettings)
    phone_edge: PhoneEdgeSettings = Field(default_factory=PhoneEdgeSettings)
    kafka: KafkaSettings = Field(default_factory=KafkaSettings)
    phone_listener: PhoneListenerSettings = Field(default_factory=PhoneListenerSettings)
    phone_audio: PhoneAudioSettings = Field(default_factory=PhoneAudioSettings)
    turn: TurnSettings = Field(default_factory=TurnSettings)
    agents: AgentSettings = Field(default_factory=AgentSettings)
    activity: ActivitySettings = Field(default_factory=ActivitySettings)
    handoff: HandoffSettings = Field(default_factory=HandoffSettings)
    llm: LlmSettings = Field(default_factory=LlmSettings)
    knowledge: KnowledgeSettings = Field(default_factory=KnowledgeSettings)

    # ---------------------------------------------------------------- Local emulators
    # Google client libs read these from os.environ; compose sets them for containers.
    firestore_emulator_host: str = "localhost:8085"

    # ================================================================ Secrets — from .env ONLY
    google_api_key: SecretStr | None = None  # only if google_genai_use_vertexai is False
    openai_api_key: SecretStr | None = None  # OpenAI fallback models (`models.*.fallback`); none = no fallback
    typesafe_api_key: SecretStr | None = None
    mcp_internal_token: SecretStr | None = None  # backend -> MCP server /internal/*
    google_chat_webhook_url: SecretStr | None = None
    meet_bot_google_account: str | None = None  # reference: the signed-in account the Meet transport uses
    meet_bot_token: SecretStr | None = None  # backend -> meet bot POST /join (bearer)
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    tavily_api_key: SecretStr | None = None  # web_search tools
    google_oauth_client_id: str | None = None  # Desktop OAuth client for the bot account's Calendar
    google_oauth_client_secret: SecretStr | None = None
    google_calendar_refresh_token: SecretStr | None = None  # written by `make calendar-auth`
    jira_api_token: SecretStr | None = None  # ticketing.system = "jira"
    servicenow_password: SecretStr | None = None  # ticketing.system = "servicenow"
    neo4j_password: SecretStr | None = None  # knowledge graph + vector store (NEO4J_PASSWORD)
    auth_secret: SecretStr | None = None  # signs WebSocket tickets / act-as assertions (backend + voice agent)
    sso_client_secret: SecretStr | None = None  # the OIDC client secret, when SSO is enabled
    twilio_account_sid: SecretStr | None = None  # caller agent (caller.provider = "twilio")
    twilio_auth_token: SecretStr | None = None  # also checks the X-Twilio-Signature of Twilio's webhooks
    phone_edge_token: SecretStr | None = None  # MIVA -> miva_phone on the phone edge VM (bearer)
    phone_audio_token: SecretStr | None = None  # phone edge's call audio client -> miva-wss (bearer)

    @field_validator(
        "google_api_key",
        "openai_api_key",
        "typesafe_api_key",
        "mcp_internal_token",
        "google_chat_webhook_url",
        "meet_bot_google_account",
        "langfuse_public_key",
        "langfuse_secret_key",
        "meet_bot_token",
        "tavily_api_key",
        "google_oauth_client_id",
        "google_oauth_client_secret",
        "google_calendar_refresh_token",
        "jira_api_token",
        "servicenow_password",
        "neo4j_password",
        "auth_secret",
        "sso_client_secret",
        "twilio_account_sid",
        "twilio_auth_token",
        "phone_edge_token",
        "phone_audio_token",
        mode="before",
    )
    @classmethod
    def _blank_is_unset(cls, v: object) -> object:
        return None if isinstance(v, str) and not v.strip() else v

    def mcp_agent_url(self, agent: str) -> str:
        """The MCP endpoint for one agent. The endpoint IS the caller's identity for tool access."""
        return f"{self.mcp_url.rstrip('/')}/agents/{agent}/mcp"

    def phone_mcp_agent_url(self, agent: str) -> str:
        """The agent's miva-phone-mcp endpoint: the paired phone's tools (same dispatcher, same identity rule)."""
        return f"{self.mcp_url.rstrip('/')}/phone/agents/{agent}/mcp"


@lru_cache
def settings() -> Settings:
    return Settings()
