terraform {
  required_version = ">= 1.9"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.7"
    }
  }

  # State lives in the GCS bucket made by ./bootstrap. The bucket and prefix are given per environment:
  #   terraform init -backend-config=envs/staging.gcs.tfbackend
  backend "gcs" {}
}

provider "google" {
  project = var.project_id
  region  = var.region

  # Billing budgets and a few other APIs need a quota project when you run with your own gcloud login.
  user_project_override = true
  billing_project       = var.project_id

  default_labels = local.labels
}
