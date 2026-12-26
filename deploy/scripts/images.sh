#!/usr/bin/env bash
# make gke-images: build and push every MIVA image on Cloud Build with the environment's build service account.
#   deploy/scripts/images.sh <tag>
set -euo pipefail
cd "$(dirname "$0")/../.."
tag="$1"

v=$(cd infra/terraform && terraform output -json deploy_values)
get() { python3 -c "import sys,json;print(json.load(sys.stdin)['$1'])" <<<"$v"; }
project=$(get project)
region=$(get region)

echo "building tag $tag in $project ($region); the upload skips everything git ignores"
gcloud builds submit . \
  --project "$project" --region "$region" \
  --config deploy/cloudbuild.yaml \
  --substitutions "_REPO=$(get image_repository),_TAG=$tag" \
  --service-account "projects/$project/serviceAccounts/$(get build_service_account)" \
  --gcs-source-staging-dir "gs://$(get build_source_bucket)/source"
