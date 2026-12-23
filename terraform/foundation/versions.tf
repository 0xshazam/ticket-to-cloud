terraform {
  required_version = ">= 1.9"

  # The storage account is given at init. First run: see docs/install.md.
  backend "azurerm" {
    container_name   = "tfstate"
    key              = "foundation.tfstate"
    use_azuread_auth = true
  }

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.0"
    }
  }
}

provider "azurerm" {
  features {}

  resource_provider_registrations = "none"

  storage_use_azuread = true
}
