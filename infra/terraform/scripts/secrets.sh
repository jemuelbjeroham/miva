#!/usr/bin/env bash
# make infra-secrets: which of this environment's Secret Manager secrets still have no value.
set -euo pipefail
cd "$(dirname "$0")/.."

project=$(sed -nE 's/^project_id *= *"([^"]+)".*/\1/p' "envs/$1.tfvars")
missing=0
for s in $(terraform output -json secrets_to_fill | python3 -c 'import sys,json;print(" ".join(json.load(sys.stdin)))'); do
  if [[ -n "$(gcloud secrets versions list "$s" --project "$project" --filter=state:ENABLED --limit=1 --format='value(name)' 2>/dev/null)" ]]; then
    printf '  \033[32mset\033[0m    %s\n' "$s"
  else
    printf '  \033[33mempty\033[0m  %s\n' "$s"; missing=$((missing + 1))
  fi
done
echo
echo "$missing empty. Fill one (the value is read from stdin, never echoed):"
echo "  read -rs V && printf '%s' \"\$V\" | gcloud secrets versions add <NAME> --data-file=- --project $project; unset V"
