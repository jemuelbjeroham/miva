# MIVA on GCP: Terraform

The cloud foundation MIVA runs on: one **GKE Autopilot** cluster per environment, with the network, data
stores, secrets, identities, edge and alerts around it. The workloads themselves are deployed into the cluster
by the Helm chart (next step), not by Terraform.

Not part of this deployment: the phone stack (phone edge VM, miva-wss, miva-turn, phone events listener, phone
simulator) and Kafka, which only the phone events use. The Twilio caller agent is off unless
`enable_caller_agent = true`.

## What it creates

| File | Resources |
|---|---|
| `apis.tf` | The Google APIs MIVA needs (Vertex AI, GKE, Memorystore, Secret Manager, Certificate Manager, …) |
| `network.tf` | VPC + subnet (pod / service ranges, flow logs), Cloud Router + **Cloud NAT on one static IP**, private services access for Memorystore |
| `gke.tf` | **GKE Autopilot**: private nodes, control plane reached through its **IAM-checked DNS endpoint** (IP endpoint off), Gateway API, Secret Manager add-on, weekend maintenance window, its own node service account |
| `registry.tf` | Artifact Registry `miva` (immutable tags = git shas, cleanup policy, vulnerability scanning) |
| `redis.tf` | **Memorystore for Redis** (AUTH + TLS, private only); its AUTH string and CA written to Secret Manager |
| `secrets.tf` | Every app secret, **created empty**, each readable only by the workloads that use it (`locals.tf`) |
| `iam.tf` | One Google service account per workload (backend, mcp-server, voice-agent, meet-bot, ingestion, caller-agent), least-privilege roles, bound to its Kubernetes service account `miva/<name>` by **Workload Identity** |
| `storage.tf` | Private media bucket (meeting keyframes, transcripts), deleted after `media_retention_days` |
| `edge.tf` | Global static IP for the Gateway, Google-managed certificate (Certificate Manager, DNS-authorised), TLS 1.2+ policy, **Cloud Armor** (sign-in rate limit, OWASP rules in preview, L7 DDoS defence) |
| `github.tf` | **Workload Identity Federation** for GitHub Actions (only `github_repository` may use it) + a deploy service account (push images, deploy to GKE; nothing more) |
| `monitoring.tf` | Alerts: containers restarting, Redis memory, consoles unreachable (uptime check); a billing budget |
| `bootstrap/` | The versioned GCS bucket for Terraform's state (run once) |

Also: `auth.tf` generates the first admin's password (`AUTH__BOOTSTRAP_PASSWORD`), `AUTH_SECRET` and the internal
bearers into Secret Manager; `build.tf` gives Cloud Build its own service account and source bucket; with no
`domain`, the consoles get `<gateway-ip>.sslip.io` and a Google-managed certificate the load balancer proves itself.

Neo4j: staging runs it in the cluster (`neo4j_in_cluster = true`, generated password, rebuilt and reseeded with
the cluster). Prod: create an **AuraDB** instance in the same region and allow `nat_egress_ip` on it.

Trial accounts: the regional SSD quota (300 GB) covers about three Autopilot nodes' boot disks, so staging keeps
its pod requests small and puts Neo4j on a standard (HDD) disk. Ask for more `SSD_TOTAL_GB` on a paid account.

## Before you start

- `gcloud` and Terraform 1.9+ installed; `gcloud auth login` and `gcloud auth application-default login`.
- A GCP project per environment, with billing linked, and Owner on it (or the roles to create the above).
- For the certificate: a domain you control DNS for (optional at first; sign-in needs HTTPS, so set it before go-live).

## Run it (staging)

From the repo root, the Makefile does every step (`make infra-help` lists them):

```bash
make infra-install                  # installs whatever is missing (macOS, Homebrew)
make infra-check                    # tools installed? gcloud signed in? prints how to fix what's missing
make infra-login                    # gcloud + application default credentials
make infra-config ENV=staging       # envs/staging.tfvars + .gcs.tfbackend from the examples; then edit the tfvars
make infra-bootstrap ENV=staging    # once per project: the state bucket (fills in the .gcs.tfbackend)
make infra-init ENV=staging
make infra-plan ENV=staging         # review it
make infra-apply ENV=staging        # applies exactly the reviewed plan
make infra-secrets ENV=staging      # which secrets still need a value
make infra-kubeconfig               # kubectl access
```

The same by hand:

```bash
cd infra/terraform

# 1. once per project: the state bucket
(cd bootstrap && terraform init && terraform apply -var project_id=<project> -var region=asia-south1)

# 2. this environment's values (both files are git-ignored)
cp envs/staging.tfvars.example envs/staging.tfvars                  # fill in project, region, domain, repo, email
cp envs/staging.gcs.tfbackend.example envs/staging.gcs.tfbackend    # bucket = bootstrap's state_bucket output

# 3. the stack (the first apply takes about 15-20 minutes: the cluster and Redis are the slow parts)
terraform init -backend-config=envs/staging.gcs.tfbackend
terraform plan  -var-file=envs/staging.tfvars -out=staging.plan
terraform apply staging.plan
```

## Then deploy MIVA

`make gke-secrets ENV=staging` and `make gke-up ENV=staging`: see [deploy/README.md](../../deploy/README.md).
`make gke-down ENV=staging` uninstalls MIVA first (so GKE removes the load balancer it made), then destroys this.

## After the apply (by hand)

1. **Secrets**: add a value to each one you use (`terraform output secrets_to_fill`). Values never pass through
   Terraform, so they are not in the state:
   ```bash
   printf '%s' "$VALUE" | gcloud secrets versions add TYPESAFE_API_KEY --data-file=- --project <project>
   ```
2. **DNS** (if `domain` is set): create the two records from `terraform output dns_records` (A for the consoles,
   CNAME for the certificate). The certificate turns ACTIVE some minutes after the CNAME resolves.
3. **Neo4j Aura**: allow `terraform output nat_egress_ip`; put the password in `NEO4J_PASSWORD`.
4. **GitHub**: set the repository variables `GCP_PROJECT`, `GCP_REGION`, and from `terraform output github`,
   `GCP_WIF_PROVIDER` and `GCP_DEPLOY_SA`.
5. **kubectl**: `$(terraform output -raw get_credentials)`, then `kubectl get ns`.

## Check it without an account

```bash
terraform init -backend=false && terraform validate && terraform test   # Google provider mocked: plans offline
```

## Tear it down

Staging (`deletion_protection = false`): `terraform destroy -var-file=envs/staging.tfvars`. A rebuild is one
apply. The state bucket is kept (`prevent_destroy`).

## Cost (rough, per month, before Gemini / Jev / OpenAI usage)

GKE Autopilot cluster fee ~$73 (one zonal or Autopilot cluster per billing account is covered by the free tier
credit) + pods by request (~$150–300 for MIVA's footprint) + Memorystore 1 GB (~$35 BASIC, ~$70+ STANDARD_HA)
+ Cloud NAT and the load balancer (~$40–60) + AuraDB. Check in the GCP pricing calculator for your region.
