terraform {
  required_version = ">= 1.11"

  # Each laptop has its own cluster, so its own state in ~/.boxbox. No secret goes into it.
  backend "local" {}

  required_providers {
    helm = {
      source  = "hashicorp/helm"
      version = "~> 3.0"
    }
  }
}

provider "helm" {
  kubernetes = {
    config_path    = var.kubeconfig
    config_context = "boxbox"
  }
}
