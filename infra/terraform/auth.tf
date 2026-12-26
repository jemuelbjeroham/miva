# The backend creates its first admin on a first start with no users. In the cloud that password is never the
# default: Terraform generates it into Secret Manager (AUTH__BOOTSTRAP_PASSWORD) and only the backend reads it.
# Read it once to sign in, then change it on the console:
#   gcloud secrets versions access latest --secret AUTH__BOOTSTRAP_PASSWORD

resource "random_password" "bootstrap_admin" {
  length  = 24
  special = false
}

resource "google_secret_manager_secret" "bootstrap_admin" {
  secret_id = "AUTH__BOOTSTRAP_PASSWORD"
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "bootstrap_admin" {
  secret      = google_secret_manager_secret.bootstrap_admin.id
  secret_data = random_password.bootstrap_admin.result
}

resource "google_secret_manager_secret_iam_member" "bootstrap_admin" {
  secret_id = google_secret_manager_secret.bootstrap_admin.id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.workload["backend"].member
}

# Signs WebSocket tickets and act-as assertions; the backend and the voice agent share it.
resource "random_password" "auth_secret" {
  length  = 48
  special = false
}

resource "google_secret_manager_secret_version" "auth_secret" {
  secret      = google_secret_manager_secret.app["AUTH_SECRET"].id
  secret_data = random_password.auth_secret.result
}

# The internal bearers between MIVA's own services (and the in-cluster Neo4j's password): generated, never typed.
resource "random_password" "internal" {
  for_each = toset(concat(["MCP_INTERNAL_TOKEN", "MEET_BOT_TOKEN"], var.neo4j_in_cluster ? ["NEO4J_PASSWORD"] : []))
  length   = 48
  special  = false
}

resource "google_secret_manager_secret_version" "internal" {
  for_each    = random_password.internal
  secret      = google_secret_manager_secret.app[each.key].id
  secret_data = each.value.result
}
