variable "app_name" {
  type        = string
  description = "Name of the application, also used to name its resources."

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,18}[a-z0-9]$", var.app_name))
    error_message = "3 to 20 characters: lowercase letters, digits and hyphens, starting with a letter."
  }
}

variable "ticket_id" {
  type        = number
  description = "Azure Boards ticket that owns this application."
}

variable "runner_ip" {
  type        = string
  description = "Public IPv4 of the runner, the only address allowed to use SSH."

  validation {
    condition     = can(cidrhost("${var.runner_ip}/32", 0))
    error_message = "Must be one IPv4 address."
  }
}

variable "region" {
  type    = string
  default = "swedencentral"

  validation {
    condition     = var.region == "swedencentral"
    error_message = "Only swedencentral is allowed."
  }
}

variable "team" {
  type    = string
  default = ""
}

variable "resource_group_name" {
  type = string
}

variable "key_vault_name" {
  type = string
}
