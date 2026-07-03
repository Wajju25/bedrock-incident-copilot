resource "aws_cloudwatch_log_group" "collector" {
  name              = "/aws/lambda/${local.name}-collector"
  retention_in_days = var.log_retention_days
}

resource "aws_cloudwatch_log_group" "triage" {
  name              = "/aws/lambda/${local.name}-triage"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "collector" {
  function_name    = "${local.name}-collector"
  description      = "Gathers Logs Insights results, alarm history, and deployment context for an alarm."
  role             = aws_iam_role.collector.arn
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256
  handler          = "functions.collector.handler.lambda_handler"
  runtime          = "python3.12"
  architectures    = ["arm64"]
  timeout          = 120
  memory_size      = 256

  environment {
    variables = {
      LOG_GROUP_NAMES            = join(",", var.log_group_names)
      ECS_CLUSTER                = var.ecs_cluster
      EKS_CLUSTER                = var.eks_cluster
      LOOKBACK_MINUTES           = tostring(var.lookback_minutes)
      LOGS_QUERY_TIMEOUT_SECONDS = "30"
    }
  }

  depends_on = [aws_cloudwatch_log_group.collector]
}

resource "aws_lambda_function" "triage" {
  function_name    = "${local.name}-triage"
  description      = "Assembles the prompt, calls Bedrock Converse, posts to Slack, and writes the incident record."
  role             = aws_iam_role.triage.arn
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256
  handler          = "functions.triage.handler.lambda_handler"
  runtime          = "python3.12"
  architectures    = ["arm64"]
  timeout          = 120
  memory_size      = 512

  environment {
    variables = {
      BEDROCK_MODEL_ID        = var.bedrock_model_id
      BEDROCK_MAX_TOKENS      = tostring(var.bedrock_max_tokens)
      BEDROCK_MAX_INPUT_CHARS = tostring(var.bedrock_max_input_chars)
      INCIDENT_TABLE_NAME     = aws_dynamodb_table.incidents.name
      SLACK_WEBHOOK_PARAM     = aws_ssm_parameter.slack_webhook.name
      # Inline-collection settings, used only when invoked outside the workflow.
      LOG_GROUP_NAMES            = join(",", var.log_group_names)
      ECS_CLUSTER                = var.ecs_cluster
      EKS_CLUSTER                = var.eks_cluster
      LOOKBACK_MINUTES           = tostring(var.lookback_minutes)
      LOGS_QUERY_TIMEOUT_SECONDS = "30"
    }
  }

  depends_on = [aws_cloudwatch_log_group.triage]
}
