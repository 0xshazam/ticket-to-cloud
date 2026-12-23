terraform {
  required_version = ">= 1.11" # write-only values

  # One state per app. app.sh gives the storage account and the key.
  backend "azurerm" {
    container_name   = "tfstate"
    use_azuread_auth = true
  }

  required_providers {
    random = {
      source  = "hashicorp/random"
      version = "~> 3.7"
    }
    tls = {
      source  = "hashicorp/tls"
      version = "~> 4.0"
    }
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.0"
    }
  }
}

provider "azurerm" {
  features {}

  resource_provider_registrations = "none"
}
