# Terraform (TODO day5)
Resources: Artifact Registry repo `miva`, Cloud Run services (backend, voice-agent, mcp-server, ui, simulator; mcp-server ingress internal-only),
Pub/Sub topic `miva-logs` + push subscription to backend `/ingest`, Neo4j (AuraDB, or self-hosted on GKE /
a VM: graph + vector indexes; NEO4J_PASSWORD in Secret Manager), Memorystore Redis, Secret Manager secrets (TYPESAFE_API_KEY, MCP_INTERNAL_TOKEN, chat webhook),
service accounts, and Workload Identity Federation for GitHub Actions.
Until then, `gcloud run deploy --source` via `make deploy SERVICE=...` is fine.
