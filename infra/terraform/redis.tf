# Memorystore for Redis: MIVA's live incident state, sessions, leader locks. Not a system of record: on a restart
# the backend rebuilds it from Neo4j, so persistence stays off. Reachable only from the VPC, with AUTH and TLS.

resource "google_redis_instance" "state" {
  name               = "${local.prefix}-state"
  region             = var.region
  tier               = var.redis_tier
  memory_size_gb     = var.redis_memory_gb
  redis_version      = "REDIS_7_2"
  authorized_network = google_compute_network.vpc.id
  connect_mode       = "PRIVATE_SERVICE_ACCESS"

  auth_enabled            = true
  transit_encryption_mode = "SERVER_AUTHENTICATION"

  maintenance_policy {
    weekly_maintenance_window {
      day = "SUNDAY"
      start_time {
        hours   = 3
        minutes = 0
      }
    }
  }

  labels = local.labels

  depends_on = [google_service_networking_connection.private_services]
}

# The pods get the whole connection URL (with the AUTH string) and the server CA from Secret Manager. The CA file
# is mounted next to it; Memorystore's certificate names no host, so the CA is checked and the host name is not.
resource "google_secret_manager_secret" "redis_auth" {
  secret_id = "STATE__REDIS_URL"
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "redis_auth" {
  secret = google_secret_manager_secret.redis_auth.id
  secret_data = format(
    "rediss://:%s@%s:%d/0?ssl_ca_certs=%s/REDIS_CA_PEM&ssl_check_hostname=false",
    urlencode(google_redis_instance.state.auth_string),
    google_redis_instance.state.host,
    google_redis_instance.state.port,
    local.secrets_mount,
  )
}

resource "google_secret_manager_secret" "redis_ca" {
  secret_id = "REDIS_CA_PEM"
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "redis_ca" {
  secret      = google_secret_manager_secret.redis_ca.id
  secret_data = join("\n", [for c in google_redis_instance.state.server_ca_certs : c.cert])
}

resource "google_secret_manager_secret_iam_member" "redis_auth" {
  for_each  = toset(local.redis_readers)
  secret_id = google_secret_manager_secret.redis_auth.id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.workload[each.value].member
}

resource "google_secret_manager_secret_iam_member" "redis_ca" {
  for_each  = toset(local.redis_readers)
  secret_id = google_secret_manager_secret.redis_ca.id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.workload[each.value].member
}
