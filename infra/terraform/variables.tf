# ---------------------------------------------------------------- where
variable "project_id" {
  description = "The GCP project this environment runs in (one project per environment)."
  type        = string
}

variable "region" {
  description = "Region for the cluster, Redis, buckets and the NAT. Check Gemini Live is offered on Vertex AI here."
  type        = string
}

variable "environment" {
  description = "staging or prod. Used in names and labels."
  type        = string

  validation {
    condition     = contains(["staging", "prod"], var.environment)
    error_message = "environment must be staging or prod."
  }
}

variable "name" {
  description = "Prefix for every resource name."
  type        = string
  default     = "miva"
}

# ---------------------------------------------------------------- network
variable "subnet_cidr" {
  description = "Primary range of the GKE subnet (nodes)."
  type        = string
  default     = "10.10.0.0/20"
}

variable "pods_cidr" {
  description = "Secondary range for pods."
  type        = string
  default     = "10.16.0.0/14"
}

variable "services_cidr" {
  description = "Secondary range for Kubernetes services."
  type        = string
  default     = "10.20.0.0/20"
}

variable "private_services_prefix_length" {
  description = "Size of the private services access range (Memorystore lives there)."
  type        = number
  default     = 20
}

# ---------------------------------------------------------------- cluster
variable "release_channel" {
  description = "GKE release channel."
  type        = string
  default     = "REGULAR"
}

variable "control_plane_ip_endpoint" {
  description = <<-EOT
    Keep the control plane's IP endpoint on. false = reach the cluster only through its DNS endpoint, which every
    request authenticates with IAM (kubectl via `gcloud container clusters get-credentials --dns-endpoint`).
  EOT
  type        = bool
  default     = false
}

variable "master_authorized_networks" {
  description = "CIDRs that may reach the IP endpoint (only used when control_plane_ip_endpoint = true)."
  type = list(object({
    cidr = string
    name = string
  }))
  default = []
}

variable "deletion_protection" {
  description = "Protect the cluster, Redis and buckets from terraform destroy. true in prod."
  type        = bool
  default     = true
}

# ---------------------------------------------------------------- data
variable "neo4j_in_cluster" {
  description = "Run Neo4j in the cluster (staging: rebuilt and reseeded with it) with a generated password. false = AuraDB (prod)."
  type        = bool
  default     = false
}

variable "redis_tier" {
  description = "BASIC (one node) or STANDARD_HA (replica + automatic failover)."
  type        = string
  default     = "STANDARD_HA"
}

variable "redis_memory_gb" {
  description = "Memorystore size. Live incident state is small; 1 GB is plenty to start."
  type        = number
  default     = 1
}

variable "media_retention_days" {
  description = "Keyframes and meeting transcripts in the media bucket are deleted after this many days."
  type        = number
  default     = 30
}

# ---------------------------------------------------------------- edge
variable "domain" {
  description = <<-EOT
    Public host name of the consoles, e.g. miva.example.com. Empty = no certificate yet (the Gateway gets an IP only).
    The session cookie is HTTPS-only in the cloud, so sign-in needs this set.
  EOT
  type        = string
  default     = ""
}

variable "use_sslip" {
  description = "With no domain: serve the consoles on <gateway-ip>.sslip.io with a Google-managed certificate."
  type        = bool
  default     = true
}

variable "auth_rate_limit_per_minute" {
  description = "Cloud Armor: sign-in requests allowed per client IP per minute before 429."
  type        = number
  default     = 30
}

variable "waf_preview" {
  description = "Cloud Armor WAF rules only log (preview) instead of blocking. Start true, read the logs, then false."
  type        = bool
  default     = true
}

# ---------------------------------------------------------------- workloads
variable "enable_caller_agent" {
  description = "Deploy the Twilio caller agent's identity and secrets (on-call paging)."
  type        = bool
  default     = false
}

# ---------------------------------------------------------------- CI/CD
variable "github_repository" {
  description = "owner/repo allowed to deploy through Workload Identity Federation. Empty = no GitHub federation."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------- alerts and cost
variable "alert_email" {
  description = "Where alerts go. Empty = alert policies are created without a notification channel."
  type        = string
  default     = ""
}

variable "billing_account" {
  description = "Billing account ID (XXXXXX-XXXXXX-XXXXXX) for the budget alert. Empty = no budget."
  type        = string
  default     = ""
}

variable "monthly_budget" {
  description = "Monthly budget in the billing account's currency."
  type        = number
  default     = 600
}
