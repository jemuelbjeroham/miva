# Workload identities: one Google service account per workload, least privilege, bound to the Kubernetes service
# account <namespace>/<workload> through Workload Identity Federation for GKE. The Helm chart annotates each KSA
# with `iam.gke.io/gcp-service-account: <email>` (output `workload_service_accounts`).

resource "google_service_account" "workload" {
  for_each = local.workloads

  account_id   = substr("${local.prefix}-${each.key}", 0, 30)
  display_name = "MIVA ${var.environment} ${each.key}"
  depends_on   = [google_project_service.apis]
}

resource "google_project_iam_member" "workload" {
  for_each = local.workload_roles

  project = var.project_id
  role    = each.value.role
  member  = google_service_account.workload[each.value.workload].member
}

resource "google_service_account_iam_member" "workload_identity" {
  for_each = local.workloads

  service_account_id = google_service_account.workload[each.key].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "serviceAccount:${var.project_id}.svc.id.goog[${each.value.namespace}/${each.key}]"

  # The identity pool <project>.svc.id.goog exists once the cluster does.
  depends_on = [google_container_cluster.miva]
}
