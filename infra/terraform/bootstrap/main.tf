# Run once per project, before the main stack: the GCS bucket that holds Terraform's state.
# Its own state is local (bootstrap/terraform.tfstate, git-ignored); losing it only means importing the bucket.
#   cd infra/terraform/bootstrap
#   terraform init && terraform apply -var project_id=<project> -var region=<region>

terraform {
  required_version = ">= 1.9"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }
}

variable "project_id" {
  type = string
}

variable "region" {
  type = string
}

provider "google" {
  project = var.project_id
  region  = var.region
}

resource "google_project_service" "storage" {
  service            = "storage.googleapis.com"
  disable_on_destroy = false
}

# The main stack reads the project and turns on its APIs: these two must be on before its first plan.
resource "google_project_service" "bootstrap" {
  for_each           = toset(["cloudresourcemanager.googleapis.com", "serviceusage.googleapis.com"])
  service            = each.value
  disable_on_destroy = false
}

resource "google_storage_bucket" "tfstate" {
  name     = "${var.project_id}-miva-tfstate"
  location = var.region

  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  versioning {
    enabled = true # every state write is kept; a bad apply can be rolled back
  }

  lifecycle_rule {
    condition {
      num_newer_versions = 30
    }
    action {
      type = "Delete"
    }
  }

  lifecycle {
    prevent_destroy = true
  }

  depends_on = [google_project_service.storage]
}

output "state_bucket" {
  value = google_storage_bucket.tfstate.name
}
