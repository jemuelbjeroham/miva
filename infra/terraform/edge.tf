# The way in: one global external HTTPS load balancer, made by the GKE Gateway (gke-l7-global-external-managed)
# from the Helm chart. Terraform owns what must outlive the cluster's objects: the static IP, the certificate,
# the TLS policy and the Cloud Armor policy. The chart refers to them by name (outputs).
#
#   https://<domain>/         -> ui
#   https://<domain>/api/*    -> backend
#   https://<domain>/voice, /chat -> voice-agent (WebSockets)
# The MCP server, ingestion and the simulator have no route from outside.

resource "google_compute_global_address" "gateway" {
  name       = "${local.prefix}-gateway"
  depends_on = [google_project_service.apis]
}

resource "google_compute_ssl_policy" "modern" {
  name            = "${local.prefix}-tls"
  profile         = "MODERN"
  min_tls_version = "TLS_1_2"
  depends_on      = [google_project_service.apis]
}

# ---------------------------------------------------------------- certificate
# With a domain: proven by a DNS CNAME (output dns_records). With sslip.io: proven by the load balancer itself
# (Google fetches a token through the Gateway's IP), so it turns ACTIVE some minutes after the Gateway is up.
resource "google_certificate_manager_dns_authorization" "consoles" {
  count  = var.domain == "" ? 0 : 1
  name   = "${local.prefix}-dns-auth"
  domain = var.domain

  depends_on = [google_project_service.apis]
}

resource "google_certificate_manager_certificate" "consoles" {
  count = local.tls ? 1 : 0
  name  = "${local.prefix}-consoles"
  scope = "DEFAULT"

  managed {
    domains            = [local.host]
    dns_authorizations = var.domain == "" ? null : [google_certificate_manager_dns_authorization.consoles[0].id]
  }
}

resource "google_certificate_manager_certificate_map" "consoles" {
  count = local.tls ? 1 : 0
  name  = "${local.prefix}-certmap"
}

resource "google_certificate_manager_certificate_map_entry" "consoles" {
  count        = local.tls ? 1 : 0
  name         = "${local.prefix}-consoles"
  map          = google_certificate_manager_certificate_map.consoles[0].name
  hostname     = local.host
  certificates = [google_certificate_manager_certificate.consoles[0].id]
}

# ---------------------------------------------------------------- Cloud Armor
resource "google_compute_security_policy" "edge" {
  name        = "${local.prefix}-edge"
  description = "MIVA consoles: sign-in rate limit, OWASP rules, L7 DDoS defence"
  type        = "CLOUD_ARMOR"

  adaptive_protection_config {
    layer_7_ddos_defense_config {
      enable = true
    }
  }

  # Sign-in: a client IP gets auth_rate_limit_per_minute tries a minute, then 429 for the rest of the minute.
  rule {
    priority    = 1000
    action      = "throttle"
    description = "rate limit sign-in"
    match {
      expr {
        expression = "request.path.startsWith('/api/auth/')"
      }
    }
    rate_limit_options {
      conform_action = "allow"
      exceed_action  = "deny(429)"
      enforce_on_key = "IP"
      rate_limit_threshold {
        count        = var.auth_rate_limit_per_minute
        interval_sec = 60
      }
    }
  }

  # The backend leaves /ingest open (the simulator pushes logs without a session). From outside it never is:
  # the simulator reaches it inside the cluster, so the edge refuses it.
  rule {
    priority    = 900
    action      = "deny(403)"
    description = "no log ingest from outside"
    match {
      expr {
        expression = "request.path.urlDecode().lower().matches('^/api/+ingest$') || request.path.urlDecode().lower().matches('^/api/+ingest/')"
      }
    }
  }

  # OWASP top-10 rules. Incident text carries log lines that can look like SQL or script, so these start in
  # preview (log only): read the Cloud Armor logs, add exclusions, then set waf_preview = false.
  rule {
    priority    = 2000
    action      = "deny(403)"
    preview     = var.waf_preview
    description = "SQL injection"
    match {
      expr {
        expression = "evaluatePreconfiguredWaf('sqli-v33-stable', {'sensitivity': 1})"
      }
    }
  }

  rule {
    priority    = 2001
    action      = "deny(403)"
    preview     = var.waf_preview
    description = "cross-site scripting"
    match {
      expr {
        expression = "evaluatePreconfiguredWaf('xss-v33-stable', {'sensitivity': 1})"
      }
    }
  }

  rule {
    priority    = 2147483647
    action      = "allow"
    description = "default"
    match {
      versioned_expr = "SRC_IPS_V1"
      config {
        src_ip_ranges = ["*"]
      }
    }
  }

  depends_on = [google_project_service.apis]
}
