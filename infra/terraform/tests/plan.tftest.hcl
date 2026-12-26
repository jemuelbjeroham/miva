# Offline: the Google provider is mocked, so `terraform test` plans the whole stack with no account or network.
#   cd infra/terraform && terraform init -backend=false && terraform test

mock_provider "google" {
  mock_data "google_project" {
    defaults = {
      number = "123456789012"
    }
  }
}

variables {
  project_id  = "test-project"
  region      = "asia-south1"
  environment = "staging"
}

run "defaults" {
  command = plan

  assert {
    condition     = google_container_cluster.miva.enable_autopilot
    error_message = "the cluster must be Autopilot"
  }

  assert {
    condition     = !contains(keys(local.workloads), "caller-agent")
    error_message = "the caller agent is off unless enable_caller_agent"
  }

  assert {
    condition     = !contains(keys(local.secrets), "TWILIO_AUTH_TOKEN") && !contains(keys(local.secrets), "PHONE_DIRECTORY_YAML")
    error_message = "no Twilio or phone directory secret without the caller agent"
  }

  assert {
    condition     = local.secrets["TYPESAFE_API_KEY"] == ["backend"]
    error_message = "only the backend reads the Jev key"
  }

  assert {
    condition     = local.secrets["GOOGLE_OAUTH_CLIENT_ID"] == ["mcp-server"]
    error_message = "only the MCP server (Calendar adapter) reads the bot account's OAuth client"
  }

  assert {
    condition     = !contains(local.secrets["MCP_INTERNAL_TOKEN"], "voice-agent")
    error_message = "the voice agent never gets the MCP internal token"
  }

  assert {
    condition     = length(google_certificate_manager_certificate.consoles) == 1 && length(google_certificate_manager_dns_authorization.consoles) == 0
    error_message = "with no domain, the consoles get an sslip.io certificate proven by the load balancer (no DNS record)"
  }

  assert {
    condition     = length(google_iam_workload_identity_pool.github) == 0
    error_message = "no GitHub federation without a repository"
  }

  assert {
    condition     = google_secret_manager_secret.redis_auth.secret_id == "STATE__REDIS_URL" && google_secret_manager_secret.bootstrap_admin.secret_id == "AUTH__BOOTSTRAP_PASSWORD"
    error_message = "the Redis URL and the first admin's password are generated into Secret Manager"
  }

  assert {
    condition     = length([for r in google_compute_security_policy.edge.rule : r if r.priority == 900 && r.action == "deny(403)"]) == 1
    error_message = "the edge refuses /api/ingest"
  }

  assert {
    condition     = !contains(keys(local.workloads), "neo4j") && !contains(keys(random_password.internal), "NEO4J_PASSWORD")
    error_message = "no Neo4j identity or generated password unless neo4j_in_cluster"
  }

  assert {
    condition     = google_storage_bucket.media.public_access_prevention == "enforced"
    error_message = "the media bucket must never be public"
  }

  assert {
    condition     = google_redis_instance.state.auth_enabled && google_redis_instance.state.transit_encryption_mode == "SERVER_AUTHENTICATION"
    error_message = "Redis needs AUTH and TLS"
  }
}

run "no_tls" {
  command = plan

  variables {
    use_sslip = false
  }

  assert {
    condition     = length(google_certificate_manager_certificate.consoles) == 0 && local.host == ""
    error_message = "no domain and no sslip.io: plain HTTP, no certificate"
  }
}

run "staging_neo4j" {
  command = plan

  variables {
    neo4j_in_cluster = true
  }

  assert {
    condition     = local.secrets["NEO4J_PASSWORD"] == ["backend", "ingestion", "neo4j"] && contains(keys(random_password.internal), "NEO4J_PASSWORD")
    error_message = "the in-cluster Neo4j reads its own generated password, with the backend and ingestion"
  }
}

run "everything_on" {
  command = plan

  variables {
    environment         = "prod"
    domain              = "miva.example.com"
    github_repository   = "owner/repo"
    alert_email         = "oncall@example.com"
    billing_account     = "000000-000000-000000"
    enable_caller_agent = true
  }

  assert {
    condition     = local.secrets["TWILIO_AUTH_TOKEN"] == ["caller-agent"]
    error_message = "only the caller agent reads the Twilio token"
  }

  assert {
    condition     = length(google_certificate_manager_certificate.consoles) == 1 && length(google_monitoring_uptime_check_config.consoles) == 1
    error_message = "a domain brings the certificate and the uptime check"
  }

  assert {
    condition     = google_iam_workload_identity_pool_provider.github[0].attribute_condition == "assertion.repository == 'owner/repo'"
    error_message = "only the one repository may deploy"
  }
}
