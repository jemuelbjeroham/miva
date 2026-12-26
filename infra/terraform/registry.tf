# Images for every MIVA workload: <region>-docker.pkg.dev/<project>/miva/<service>:<git sha>

resource "google_artifact_registry_repository" "miva" {
  repository_id = var.name
  location      = var.region
  format        = "DOCKER"
  description   = "MIVA images (${var.environment})"

  docker_config {
    immutable_tags = true # a tag is a git sha: it never moves
  }

  cleanup_policy_dry_run = false

  cleanup_policies {
    id     = "keep-recent"
    action = "KEEP"
    most_recent_versions {
      keep_count = 20
    }
  }

  cleanup_policies {
    id     = "delete-old"
    action = "DELETE"
    condition {
      older_than = "2592000s" # 30 days; the 20 most recent per image are kept anyway
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_artifact_registry_repository_iam_member" "nodes_pull" {
  repository = google_artifact_registry_repository.miva.name
  location   = google_artifact_registry_repository.miva.location
  role       = "roles/artifactregistry.reader"
  member     = google_service_account.gke_nodes.member
}
