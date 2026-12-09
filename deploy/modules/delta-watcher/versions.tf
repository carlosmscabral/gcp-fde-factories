# Provider constraints for the reusable External Delta Watcher Cloud Run v2 Job module.
# Consumed by Stage 02 lite-vm and HA GKE deployments without coupling to compute host types.

terraform {
  required_version = ">= 1.6.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 6.0.0, < 7.0.0"
    }
  }
}
