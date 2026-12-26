output "cluster_name" {
  value = google_container_cluster.miva.name
}

output "get_credentials" {
  description = "kubectl access through the IAM-checked DNS endpoint."
  value       = "gcloud container clusters get-credentials ${google_container_cluster.miva.name} --region ${var.region} --project ${var.project_id} --dns-endpoint"
}

output "image_repository" {
  description = "Push images here as <repo>/<service>:<git sha>."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.miva.repository_id}"
}

output "redis" {
  description = "For STATE__REDIS_URL: rediss://:<REDIS_AUTH>@<host>:<port>/0 (CA in REDIS_CA_PEM)."
  value = {
    host = google_redis_instance.state.host
    port = google_redis_instance.state.port
  }
}

output "nat_egress_ip" {
  description = "Every outbound call leaves from this IP: allow it on Neo4j Aura (and Jira / ServiceNow)."
  value       = google_compute_address.nat.address
}

output "gateway" {
  description = "Names the Helm chart's Gateway and policies refer to."
  value = {
    ip_name         = google_compute_global_address.gateway.name
    ip              = google_compute_global_address.gateway.address
    certificate_map = local.tls ? google_certificate_manager_certificate_map.consoles[0].name : null
    ssl_policy      = google_compute_ssl_policy.modern.name
    security_policy = google_compute_security_policy.edge.name
  }
}

output "consoles_url" {
  value = local.host == "" ? "http://${google_compute_global_address.gateway.address}" : "https://${local.host}"
}

output "dns_records" {
  description = "Create these at your DNS provider (the CNAME proves the domain for the managed certificate)."
  value = var.domain == "" ? [] : [
    { name = "${var.domain}.", type = "A", data = google_compute_global_address.gateway.address },
    {
      name = google_certificate_manager_dns_authorization.consoles[0].dns_resource_record[0].name
      type = google_certificate_manager_dns_authorization.consoles[0].dns_resource_record[0].type
      data = google_certificate_manager_dns_authorization.consoles[0].dns_resource_record[0].data
    },
  ]
}

output "workload_service_accounts" {
  description = "Kubernetes service account (namespace/name) -> Google service account email, for the KSA annotation."
  value       = { for k, v in local.workloads : "${v.namespace}/${k}" => google_service_account.workload[k].email }
}

output "secrets_to_fill" {
  description = "Secret Manager secrets created empty: add a version to each one you use (the generated ones are set)."
  value       = sort([for k in keys(google_secret_manager_secret.app) : k if !contains(keys(random_password.internal), k) && k != "AUTH_SECRET"])
}

output "deploy_values" {
  description = "What the Helm chart needs from this stack (make gke-deploy writes deploy/helm/miva/values-<env>.gen.yaml)."
  value = {
    project               = var.project_id
    region                = var.region
    environment           = var.environment
    host                  = local.host
    tls                   = local.tls
    image_repository      = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.miva.repository_id}"
    gateway_ip_name       = google_compute_global_address.gateway.name
    certificate_map       = local.tls ? google_certificate_manager_certificate_map.consoles[0].name : ""
    ssl_policy            = google_compute_ssl_policy.modern.name
    security_policy       = google_compute_security_policy.edge.name
    media_bucket          = google_storage_bucket.media.name
    secrets_mount         = local.secrets_mount
    service_accounts      = { for k, v in local.workloads : k => google_service_account.workload[k].email }
    build_service_account = google_service_account.build.email
    build_source_bucket   = google_storage_bucket.build_source.name
    # every secret a workload may read (granted in IAM); the chart mounts the ones that have a value
    secret_readers = { for w in keys(local.workloads) : w => concat(
      [for name, readers in local.secrets : name if contains(readers, w)],
      contains(local.redis_readers, w) ? ["STATE__REDIS_URL", "REDIS_CA_PEM"] : [],
      w == "backend" ? ["AUTH__BOOTSTRAP_PASSWORD"] : [],
    ) }
  }
}

output "media_bucket" {
  value = google_storage_bucket.media.name
}

output "github" {
  description = "Set these as GitHub Actions variables (GCP_WIF_PROVIDER, GCP_DEPLOY_SA)."
  value = var.github_repository == "" ? null : {
    workload_identity_provider = google_iam_workload_identity_pool_provider.github[0].name
    deploy_service_account     = google_service_account.deploy[0].email
  }
}
