# Media the agents write (meeting keyframes, transcripts). Private, uniform access, deleted after a retention
# period. Pods see no local disk that survives a restart, so nothing MIVA keeps may live on the container's disk.

resource "google_storage_bucket" "media" {
  name     = "${var.project_id}-${local.prefix}-media"
  location = var.region

  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = !var.deletion_protection

  lifecycle_rule {
    condition {
      age = var.media_retention_days
    }
    action {
      type = "Delete"
    }
  }

  labels = local.labels

  depends_on = [google_project_service.apis]
}

resource "google_storage_bucket_iam_member" "media" {
  for_each = { for k, v in local.workloads : k => v if v.media }

  bucket = google_storage_bucket.media.name
  role   = "roles/storage.objectUser"
  member = google_service_account.workload[each.key].member
}
