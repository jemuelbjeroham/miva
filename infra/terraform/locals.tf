locals {
  prefix = "${var.name}-${var.environment}"

  labels = {
    app         = var.name
    environment = var.environment
    managed_by  = "terraform"
  }

  # ---------------------------------------------------------------- workloads
  # One Google service account per workload that calls Google APIs, bound to its Kubernetes service account
  # (namespace/name) through Workload Identity. No keys anywhere. Workloads that call no Google API (ui, simulator)
  # get no Google identity. The phone stack (phone edge, miva-wss, miva-turn, phone listener) and Kafka are not
  # part of this deployment.
  all_workloads = {
    backend = {
      namespace = "miva"
      roles     = ["roles/aiplatform.user", "roles/cloudtrace.agent"]
      media     = true
    }
    mcp-server = {
      namespace = "miva"
      roles     = ["roles/cloudtrace.agent"]
      media     = false
    }
    voice-agent = {
      namespace = "miva"
      roles     = ["roles/aiplatform.user", "roles/cloudtrace.agent"]
      media     = true
    }
    meet-bot = {
      namespace = "miva"
      roles     = ["roles/aiplatform.user", "roles/cloudtrace.agent"]
      media     = true
    }
    ingestion = {
      namespace = "miva"
      roles     = ["roles/aiplatform.user", "roles/cloudtrace.agent"]
      media     = false
    }
    caller-agent = {
      namespace = "miva"
      roles     = ["roles/cloudtrace.agent"]
      media     = false
    }
    neo4j = { # in-cluster Neo4j (neo4j_in_cluster): only reads its own password
      namespace = "miva"
      roles     = []
      media     = false
    }
  }

  workloads = {
    for k, v in local.all_workloads : k => v
    if(k != "caller-agent" || var.enable_caller_agent) && (k != "neo4j" || var.neo4j_in_cluster)
  }

  workload_roles = merge([
    for w, cfg in local.workloads : { for r in cfg.roles : "${w}|${r}" => { workload = w, role = r } }
  ]...)

  # ---------------------------------------------------------------- secrets
  # Secret Manager secret (env var name) -> the workloads that may read it. Terraform makes only the empty
  # secrets and the access; the values are added with gcloud (README), so no app secret ever sits in the state.
  # MEET_BOT_TOKEN is the internal bearer every service checks on its private routes.
  all_secrets = {
    GOOGLE_API_KEY                = ["backend", "voice-agent", "meet-bot", "ingestion"] # Gemini API (until Vertex)
    TYPESAFE_API_KEY              = ["backend"]
    OPENAI_API_KEY                = ["backend", "voice-agent"]
    MCP_INTERNAL_TOKEN            = ["backend", "mcp-server"]
    MEET_BOT_TOKEN                = ["backend", "mcp-server", "voice-agent", "meet-bot", "ingestion", "caller-agent"]
    AUTH_SECRET                   = ["backend", "voice-agent", "meet-bot"]
    SSO_CLIENT_SECRET             = ["backend"]
    NEO4J_PASSWORD                = ["backend", "ingestion", "neo4j"]
    GOOGLE_CHAT_WEBHOOK_URL       = ["backend", "mcp-server"]
    LANGFUSE_PUBLIC_KEY           = ["backend", "mcp-server", "voice-agent", "meet-bot", "ingestion"]
    LANGFUSE_SECRET_KEY           = ["backend", "mcp-server", "voice-agent", "meet-bot", "ingestion"]
    TAVILY_API_KEY                = ["mcp-server"]
    GOOGLE_OAUTH_CLIENT_ID        = ["mcp-server"] # the bot account's Calendar (meeting_create)
    GOOGLE_OAUTH_CLIENT_SECRET    = ["mcp-server"]
    GOOGLE_CALENDAR_REFRESH_TOKEN = ["mcp-server"]
    JIRA_API_TOKEN                = ["mcp-server"]
    SERVICENOW_PASSWORD           = ["mcp-server"]
    TWILIO_ACCOUNT_SID            = ["caller-agent"]
    TWILIO_AUTH_TOKEN             = ["caller-agent"]
    PHONE_DIRECTORY_YAML          = ["caller-agent"] # mounted as the file policies/phone_directory.yaml
    PEOPLE_LOCAL_YAML             = ["backend", "voice-agent", "meet-bot"] # file policies/people.local.yaml (real people)
  }

  secrets = {
    for name, readers in local.all_secrets : name => [for w in readers : w if contains(keys(local.workloads), w)]
    if length([for w in readers : w if contains(keys(local.workloads), w)]) > 0
  }

  secret_access = merge([
    for name, readers in local.secrets : { for w in readers : "${name}|${w}" => { secret = name, workload = w } }
  ]...)

  # Written by Terraform itself (redis.tf, auth.tf): the Redis URL with its AUTH string, its CA, the first admin's
  # password. Secret files are mounted at secrets_mount; each file name is the env var the pod gets.
  redis_readers = ["backend", "voice-agent"]
  secrets_mount = "/var/run/miva-secrets"

  # The consoles' host: the domain, else <ip>.sslip.io (a public DNS name that resolves to the Gateway's IP), so
  # staging has real HTTPS (and a Secure session cookie) without owning a domain.
  host = var.domain != "" ? var.domain : (var.use_sslip ? "${replace(google_compute_global_address.gateway.address, ".", "-")}.sslip.io" : "")
  tls  = var.domain != "" || var.use_sslip
}
