# GKE Autopilot: Google runs the nodes; pods are billed by what they request. Private nodes, Dataplane V2 (network
# policies enforced), Workload Identity, Gateway API and the Secret Manager add-on are on.

resource "google_service_account" "gke_nodes" {
  account_id   = "${local.prefix}-nodes"
  display_name = "MIVA ${var.environment} GKE nodes"
  depends_on   = [google_project_service.apis]
}

resource "google_project_iam_member" "gke_nodes" {
  project = var.project_id
  role    = "roles/container.defaultNodeServiceAccount"
  member  = google_service_account.gke_nodes.member
}

resource "google_container_cluster" "miva" {
  name     = local.prefix
  location = var.region

  enable_autopilot = true

  network    = google_compute_network.vpc.id
  subnetwork = google_compute_subnetwork.gke.id

  ip_allocation_policy {
    cluster_secondary_range_name  = "pods"
    services_secondary_range_name = "services"
  }

  private_cluster_config {
    enable_private_nodes = true
  }

  control_plane_endpoints_config {
    dns_endpoint_config {
      allow_external_traffic = true # every request through the DNS endpoint is checked by IAM
    }
    ip_endpoints_config {
      enabled = var.control_plane_ip_endpoint
    }
  }

  dynamic "master_authorized_networks_config" {
    for_each = var.control_plane_ip_endpoint ? [1] : []
    content {
      dynamic "cidr_blocks" {
        for_each = var.master_authorized_networks
        content {
          cidr_block   = cidr_blocks.value.cidr
          display_name = cidr_blocks.value.name
        }
      }
    }
  }

  release_channel {
    channel = var.release_channel
  }

  gateway_api_config {
    channel = "CHANNEL_STANDARD"
  }

  secret_manager_config {
    enabled = true
  }

  cluster_autoscaling {
    auto_provisioning_defaults {
      service_account = google_service_account.gke_nodes.email
      oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]
    }
  }

  # Upgrades only at the weekend, 02:00-08:00 UTC.
  maintenance_policy {
    recurring_window {
      start_time = "2026-01-03T02:00:00Z"
      end_time   = "2026-01-03T08:00:00Z"
      recurrence = "FREQ=WEEKLY;BYDAY=SA,SU"
    }
  }

  security_posture_config {
    mode               = "BASIC"
    vulnerability_mode = "VULNERABILITY_BASIC"
  }

  deletion_protection = var.deletion_protection

  depends_on = [
    google_project_service.apis,
    google_project_iam_member.gke_nodes,
  ]
}
