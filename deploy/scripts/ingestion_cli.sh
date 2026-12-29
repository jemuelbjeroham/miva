#!/bin/sh
# Runs the ingestion CLI inside the ingestion pod (piped in by `make gke-learned` / `make gke-forget`).
# kubectl exec skips the pod's entrypoint, so the mounted secrets are exported here first, inside the pod;
# nothing is printed.
for f in /var/run/miva-secrets/*; do
  [ -f "$f" ] && export "$(basename "$f")=$(cat "$f")"
done
exec /app/.venv/bin/python -m miva_ingestion "$@"
