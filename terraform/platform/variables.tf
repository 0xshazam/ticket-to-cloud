variable "kubeconfig" {
  type = string
}

variable "laptop" {
  description = "Name shown on the lock, the alerts and the dashboard"
  type        = string
}

variable "agent_version" {
  type = string
}

variable "agent_enabled" {
  description = "Two agents may only run together when both use the lock"
  type        = bool
  default     = false
}

variable "settings_hash" {
  description = "Changes when the settings of the agent change"
  type        = string
}

variable "telegram_chat_id" {
  type = number
}

variable "runbook_url" {
  description = "Address of docs/runbooks.md, ending with # (empty: no link in the alerts)"
  type        = string
  default     = ""
}
