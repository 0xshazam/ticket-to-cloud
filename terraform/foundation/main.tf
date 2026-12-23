# Shared by all apps, never deleted.

locals {
  tags = { app = "platform", team = var.team }
}

data "azurerm_client_config" "current" {}

resource "azurerm_storage_account" "main" {
  #checkov:skip=CKV_AZURE_59:Our laptops change address and we have no private network. Access needs a role, the account keys are off
  #checkov:skip=CKV2_AZURE_33:Our laptops change address and we have no private network. Access needs a role, the account keys are off
  #checkov:skip=CKV_AZURE_206:One region is allowed. Deleted files are kept 7 days
  #checkov:skip=CKV_AZURE_33:We do not use queues
  #checkov:skip=CKV2_AZURE_1:Already encrypted with a key managed by Microsoft, our own key adds cost and a way to lose everything
  name                     = var.storage_account_name
  resource_group_name      = var.resource_group_name
  location                 = var.region
  account_tier             = "Standard"
  account_replication_type = "LRS"
  min_tls_version          = "TLS1_2"
  tags                     = local.tags

  # Roles only, no account key.
  shared_access_key_enabled       = false
  default_to_oauth_authentication = true
  allow_nested_items_to_be_public = false

  # Deleted files are kept 7 days.
  blob_properties {
    versioning_enabled = true

    delete_retention_policy {
      days = 7
    }

    container_delete_retention_policy {
      days = 7
    }
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "azurerm_storage_container" "main" {
  #checkov:skip=CKV2_AZURE_21:Read logs need a paid log workspace. Only the Service Principal and the team have a role
  for_each = {
    tfstate = "Terraform state, one file per app"
    backups = "Database backups"
    agent   = "Lock, ticket progress and decision log of the AI agent"
  }

  name               = each.key
  storage_account_id = azurerm_storage_account.main.id

  lifecycle {
    prevent_destroy = true
  }
}

resource "azurerm_key_vault" "main" {
  #checkov:skip=CKV_AZURE_109:Our laptops change address and we have no private network. Access needs a role
  #checkov:skip=CKV_AZURE_189:Our laptops change address and we have no private network. Access needs a role
  #checkov:skip=CKV2_AZURE_32:Our laptops change address and we have no private network. Access needs a role
  #checkov:skip=CKV_AZURE_42:Purge protection can never be turned off again. A deleted secret is already kept 7 days
  #checkov:skip=CKV_AZURE_110:Purge protection can never be turned off again. A deleted secret is already kept 7 days
  name                       = var.key_vault_name
  resource_group_name        = var.resource_group_name
  location                   = var.region
  tenant_id                  = data.azurerm_client_config.current.tenant_id
  sku_name                   = "standard"
  rbac_authorization_enabled = true
  soft_delete_retention_days = 7
  tags                       = local.tags

  lifecycle {
    prevent_destroy = true
  }
}
