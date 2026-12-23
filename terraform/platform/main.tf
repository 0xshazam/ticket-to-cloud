locals {
  files = "${path.module}/../../kubernetes"
}

# Prometheus, Alertmanager and Grafana.
resource "helm_release" "monitoring" {
  name       = "monitoring"
  namespace  = "monitoring"
  repository = "https://prometheus-community.github.io/helm-charts"
  chart      = "kube-prometheus-stack"
  version    = "88.1.5"
  timeout    = 900

  values = [
    file("${local.files}/monitoring/values.yaml"),
    yamlencode({
      # No alert about an agent that we turned off.
      additionalPrometheusRulesMap = var.agent_enabled ? { boxbox = yamldecode(file("${local.files}/monitoring/alerts.yaml")) } : {}

      prometheus = { prometheusSpec = { externalLabels = { laptop = var.laptop } } }

      alertmanager = { config = {
        route = {
          receiver        = "telegram"
          group_by        = ["alertname", "app"]
          group_wait      = "10s"
          group_interval  = "1m"
          repeat_interval = "1h"
          routes          = []
        }
        inhibit_rules = []
        receivers = [{
          name = "telegram"
          telegram_configs = [{
            bot_token_file = "/etc/alertmanager/secrets/telegram/token"
            chat_id        = var.telegram_chat_id
            parse_mode     = "HTML"
            send_resolved  = true
            message        = templatefile("${local.files}/monitoring/telegram.tmpl", { runbook = var.runbook_url })
          }]
        }]
      } }

      grafana = { dashboards = { default = { boxbox = { json = replace(file("${local.files}/monitoring/dashboard.json"), "__LAPTOP__", var.laptop) } } } }
    }),
  ]
}

# If the new version never becomes ready, Helm puts the previous one back.
resource "helm_release" "agent" {
  name      = "agent"
  namespace = "agent"
  chart     = "${local.files}/agent"
  atomic    = true
  timeout   = 240

  values = [yamlencode({
    image        = "hsagent:${var.agent_version}"
    replicas     = var.agent_enabled ? 1 : 0
    laptop       = var.laptop
    settingsHash = "${var.settings_hash}-${substr(filesha256("${local.files}/agent/templates/agent.yaml"), 0, 8)}" # Helm ignores a chart whose version did not change
  })]

  depends_on = [helm_release.monitoring]
}
