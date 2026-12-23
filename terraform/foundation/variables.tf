variable "resource_group_name" {
  description = "Must exist already"
  type        = string
}

variable "storage_account_name" {
  description = "Unique in all Azure: 3 to 24 lowercase letters and digits"
  type        = string
}

variable "key_vault_name" {
  description = "Unique in all Azure"
  type        = string
}

variable "region" {
  type    = string
  default = "swedencentral"
}

variable "team" {
  description = "Value of the tag team"
  type        = string
  default     = "boxbox"
}
