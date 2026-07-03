resource "aws_ssm_parameter" "slack_webhook" {
  name        = "/${local.name}/slack-webhook-url"
  description = "Slack incoming-webhook URL for incident notifications."
  type        = "SecureString"
  value       = var.slack_webhook_url
}
