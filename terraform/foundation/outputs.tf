output "storage_account" {
  value = azurerm_storage_account.main.name
}

output "key_vault" {
  value = azurerm_key_vault.main.name
}
