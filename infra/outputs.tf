output "state_machine_arn" {
  description = "ARN of the incident-triage state machine."
  value       = aws_sfn_state_machine.incident_triage.arn
}

output "incident_table_name" {
  description = "DynamoDB incident-history table name (pass to the CLI via --table)."
  value       = aws_dynamodb_table.incidents.name
}

output "collector_function_name" {
  description = "Context collector Lambda function name."
  value       = aws_lambda_function.collector.function_name
}

output "triage_function_name" {
  description = "Triage Lambda function name."
  value       = aws_lambda_function.triage.function_name
}

output "event_rule_name" {
  description = "EventBridge rule that starts the workflow."
  value       = aws_cloudwatch_event_rule.alarm_state_change.name
}

output "slack_webhook_parameter" {
  description = "SSM parameter holding the Slack webhook URL."
  value       = aws_ssm_parameter.slack_webhook.name
}
