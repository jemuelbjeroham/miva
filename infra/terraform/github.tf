# GitHub Actions deploys with Workload Identity Federation: GitHub's OIDC token is exchanged for a short-lived
# token of the deploy service account. No JSON key exists. Only the one repository can use it; prod should also
# use a GitHub environment with required reviewers.

resource "google_iam_workload_identity_pool" "github" {
  count = var.github_repository == "" ? 0 : 1

  workload_identity_pool_id = "${local.prefix}-github"
  display_name              = "GitHub Actions (${var.environment})"

  depends_on = [google_project_service.apis]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  count = var.github_repository == "" ? 0 : 1

  workload_identity_pool_id          = google_iam_workload_identity_pool.github[0].workload_identity_pool_id
  workload_identity_pool_provider_id = "github-oidc"
  display_name                       = "GitHub OIDC"

  attribute_mapping = {
    "google.subject"        = "assertion.sub"
    "attribute.repository"  = "assertion.repository"
    "attribute.ref"         = "assertion.ref"
    "attribute.environment" = "assertion.environment"
  }
  attribute_condition = "assertion.repository == '${var.github_repository}'"

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_service_account" "deploy" {
  count = var.github_repository == "" ? 0 : 1

  account_id   = "${local.prefix}-deploy"
  display_name = "MIVA ${var.environment} GitHub deploy"
  depends_on   = [google_project_service.apis]
}

resource "google_service_account_iam_member" "deploy_wif" {
  count = var.github_repository == "" ? 0 : 1

  service_account_id = google_service_account.deploy[0].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github[0].name}/attribute.repository/${var.github_repository}"
}

# Push images, and deploy to the cluster (helm upgrade). No project-wide admin.
resource "google_artifact_registry_repository_iam_member" "deploy_push" {
  count = var.github_repository == "" ? 0 : 1

  repository = google_artifact_registry_repository.miva.name
  location   = google_artifact_registry_repository.miva.location
  role       = "roles/artifactregistry.writer"
  member     = google_service_account.deploy[0].member
}

resource "google_project_iam_member" "deploy_gke" {
  count = var.github_repository == "" ? 0 : 1

  project = var.project_id
  role    = "roles/container.developer"
  member  = google_service_account.deploy[0].member
}
