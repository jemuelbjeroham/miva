# MIVA's application secrets. Terraform creates each secret empty and grants it only to the workloads that read
# it (locals.tf). Values are added outside Terraform so they never enter the state:
#   printf '%s' "$VALUE" | gcloud secrets versions add TYPESAFE_API_KEY --data-file=-
# The pods read them through the GKE Secret Manager add-on (SecretProviderClass in the Helm chart).

resource "google_secret_manager_secret" "app" {
  for_each = local.secrets

  secret_id = each.key
  labels    = local.labels

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_iam_member" "app" {
  for_each = local.secret_access

  secret_id = google_secret_manager_secret.app[each.value.secret].id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.workload[each.value.workload].member
}
