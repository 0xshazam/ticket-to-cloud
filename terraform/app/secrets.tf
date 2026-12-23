# Secrets of this app, in the Key Vault.

data "azurerm_key_vault" "main" {
  name                = var.key_vault_name
  resource_group_name = var.resource_group_name
}

# Never written in the Terraform state.
ephemeral "random_password" "db" {
  length  = 32
  special = false # it is used inside a database URL
}

resource "azurerm_key_vault_secret" "db_password" {
  #checkov:skip=CKV_AZURE_41:It lives as long as the app and is deleted with it, an expiry date would break a running app
  name             = "${var.app_name}-db-password"
  key_vault_id     = data.azurerm_key_vault.main.id
  value_wo         = ephemeral.random_password.db.result
  value_wo_version = 1
  content_type     = "PostgreSQL password"
  tags             = local.tags
}

resource "tls_private_key" "app" {
  algorithm = "ED25519"
}

resource "azurerm_key_vault_secret" "ssh_key" {
  #checkov:skip=CKV_AZURE_41:It lives as long as the app and is deleted with it, an expiry date would break a running app
  name         = "${var.app_name}-ssh-key"
  key_vault_id = data.azurerm_key_vault.main.id
  value        = tls_private_key.app.private_key_openssh
  content_type = "SSH private key, user boxbox"
  tags         = local.tags
}
