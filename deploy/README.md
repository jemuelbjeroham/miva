# Deploying MIVA onto GKE

The cluster and everything around it come from [`infra/terraform`](../infra/terraform/README.md). This folder puts
MIVA's services into it: images built on Cloud Build, then one Helm chart.

```bash
make infra-plan ENV=staging && make infra-apply ENV=staging   # the platform (once, or after a gke-down)
make gke-secrets ENV=staging    # your .env keys -> the empty Secret Manager secrets (values never printed)
make gke-up ENV=staging         # Cloud Build images (tag = git sha) + helm upgrade --install
make gke-status ENV=staging     # pods, Gateway, certificate, the consoles' URL
make gke-chaos S=pod-crash      # demo chaos inside the simulator's pod (S=pod-crash-both | clear | list)
make gke-down ENV=staging       # stop paying: uninstall, then terraform destroy
```

Sign in at the URL `gke-status` prints as `admin`, with the generated password
(`gcloud secrets versions access latest --secret AUTH__BOOTSTRAP_PASSWORD`), then change it on the console.

## What runs

| Workload | Kind | Reached from |
|---|---|---|
| `ui` (consoles, nginx) | Deployment | the load balancer: `/` |
| `backend` | Deployment, 1 replica (in-process detector window and console bus) | load balancer `/api/*` (prefix stripped), MIVA services, the simulator |
| `voice-agent` (push-to-talk, chat) | Deployment | load balancer `/voice`, `/chat` (WebSockets, 1 h timeout) |
| `meet-bot` (joins Google Meet as MIVA) | StatefulSet + 5 Gi disk (the signed-in Chrome profile), not Spot | backend (`/join`) and MCP server (`/meet/*`) only |
| `mcp-server` (the tool gate) | Deployment | backend, voice agent and Meet bot only (NetworkPolicy) |
| `ingestion` | Deployment | MIVA services |
| `neo4j` (staging) | StatefulSet + 10 Gi disk | backend, ingestion, the seed jobs only |
| `simulator` (not MIVA) | Deployment, namespace `sim`, not Spot (14 ffmpegs: about 1.5 vCPU) | MIVA services; load balancer `/live/*` only (the wall's HLS video) |
| `graph-init`, `seed-knowledge` | Jobs, once per image tag | – |

The operator wall's video is the simulator's library (`make sim-media` once, locally): `.gcloudignore` uploads
`sim/broadcast-simulator/media/library/` (git ignores it) and the image plays it with ffmpeg. Without a built library
the wall shows no picture.

Staging's SSD quota (300 GB on a trial account) is three nodes' boot disks, so Autopilot cannot add a fourth node:
a pod that does not fit beside the others stays Pending ("GCE quota exceeded"). Keep requests close to real use.

Every pod: its own Kubernetes service account bound to its own Google service account (Workload Identity), non-root,
read-only root filesystem, all capabilities dropped. Staging runs on Spot capacity.

Secrets come from Secret Manager through the GKE add-on as files under `/var/run/miva-secrets`; a small entrypoint
exports each file as the env var it is named after, so MIVA's settings read them unchanged. A secret is mounted only
once it has a value (`make gke-deploy` checks), so an unused integration never blocks a pod.

## Signing the Meet bot in (once per disk)

The Meet bot is Chrome under a virtual display, signed in as MIVA's own Google account; the sign-in lives on its
disk, so it is needed again only after a `gke-down` (which deletes the disks). Its noVNC screen listens on the pod's
localhost, so the only way to it is your own `kubectl` credentials:

```bash
kubectl port-forward -n miva pod/meet-bot-0 6080
# open http://localhost:6080/vnc.html -> Connect
kubectl exec -n miva meet-bot-0 -- /app/.venv/bin/python -m miva_voice signin
# Chrome opens on the noVNC screen: sign in as MIVA's account, close the window, then stop the port-forward
```

Google may ask the account to confirm a sign-in from a new place (a cloud IP): confirm it from the account's phone.
Creating meetings (`meeting_create`) also needs `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` and
`GOOGLE_CALENDAR_REFRESH_TOKEN` (`make calendar-auth` locally, then `make gke-secrets`).

The way in is one global external HTTPS load balancer (GKE Gateway) with the Cloud Armor policy (sign-in rate
limit, `/api/ingest` refused from outside, OWASP rules in preview), TLS 1.2+, and a Google-managed certificate on
the domain, or on `<ip>.sslip.io` when there is none.

## Not yet

- The phone stack (phone edge VM, miva-wss, miva-turn, the phone listener, Kafka).
- Vertex AI instead of the Gemini API key (`config.GOOGLE_GENAI_USE_VERTEXAI`), once the models are confirmed there.
- The cross-encoder models in the backend image (`matcher` extra): until then the lexical matcher and reranker run.
- More than one backend replica: the detector window and console bus move to Redis first.
