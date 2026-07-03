variable "project_name" {
  description = "Name prefix for every resource."
  type        = string
  default     = "bedrock-incident-copilot"
}

variable "aws_region" {
  description = "Region to deploy into. Bedrock model access must be enabled in this region."
  type        = string
  default     = "us-east-1"
}

variable "bedrock_model_id" {
  description = <<-EOT
    Bedrock model id or cross-region inference profile id used for triage and
    the CLI, for example "anthropic.claude-sonnet-4-5" (foundation model) or
    "us.anthropic.claude-sonnet-4-5" (inference profile). IAM scoping adapts
    automatically to whichever form is supplied.
  EOT
  type        = string
  default     = "anthropic.claude-sonnet-4-5"
}

variable "slack_webhook_url" {
  description = "Slack incoming-webhook URL. Stored as an SSM SecureString parameter."
  type        = string
  sensitive   = true
}

variable "log_group_names" {
  description = "CloudWatch log groups the collector queries with Logs Insights."
  type        = list(string)
  default     = []
}

variable "ecs_cluster" {
  description = "ECS cluster name for deployment-context collection. Empty disables ECS lookups."
  type        = string
  default     = ""
}

variable "eks_cluster" {
  description = "EKS cluster name for cluster-status collection. Empty disables EKS lookups."
  type        = string
  default     = ""
}

variable "alarm_name_prefix" {
  description = "Only trigger on alarms whose name starts with this prefix. Empty matches all alarms."
  type        = string
  default     = ""
}

variable "lookback_minutes" {
  description = "How far back the collector looks for logs and history."
  type        = number
  default     = 60
}

variable "bedrock_max_tokens" {
  description = "Hard cap on output tokens per Bedrock call (cost guard)."
  type        = number
  default     = 1500
}

variable "bedrock_max_input_chars" {
  description = "Hard cap on prompt size in characters before a Bedrock call is refused (cost guard)."
  type        = number
  default     = 120000
}

variable "log_retention_days" {
  description = "Retention for Lambda and Step Functions log groups."
  type        = number
  default     = 30
}

variable "tags" {
  description = "Additional tags applied to all resources."
  type        = map(string)
  default     = {}
}
