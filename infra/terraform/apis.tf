locals {
  apis = [
    "aiplatform.googleapis.com",         # Gemini on Vertex AI
    "artifactregistry.googleapis.com",   # images
    "billingbudgets.googleapis.com",     # budget alert
    "certificatemanager.googleapis.com", # the Gateway's certificate
    "cloudresourcemanager.googleapis.com",
    "cloudtrace.googleapis.com",
    "compute.googleapis.com",
    "container.googleapis.com",
    "containerscanning.googleapis.com", # vulnerability scans of pushed images
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "logging.googleapis.com",
    "monitoring.googleapis.com",
    "redis.googleapis.com",
    "secretmanager.googleapis.com",
    "servicenetworking.googleapis.com", # private services access (Memorystore)
    "storage.googleapis.com",
    "sts.googleapis.com",       # Workload Identity Federation
    "telemetry.googleapis.com", # OTLP traces to Cloud Trace
  ]
}

resource "google_project_service" "apis" {
  for_each = toset(local.apis)

  service            = each.value
  disable_on_destroy = false
}
