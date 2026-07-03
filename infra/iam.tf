# Shared trust policies

data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "sfn_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["states.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "events_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
  }
}

# Context-read policy, shared by the collector role and the triage role
# (the triage function can gather context inline when invoked directly).

data "aws_iam_policy_document" "context_read" {
  statement {
    sid     = "LogsInsightsStartQuery"
    actions = ["logs:StartQuery"]
    resources = (
      length(var.log_group_names) > 0
      ? [
        for name in var.log_group_names :
        "arn:${local.partition}:logs:${local.region}:${local.account_id}:log-group:${name}:*"
      ]
      : ["arn:${local.partition}:logs:${local.region}:${local.account_id}:log-group:*"]
    )
  }

  statement {
    sid = "LogsInsightsQueryLifecycle"
    actions = [
      "logs:GetQueryResults",
      "logs:StopQuery",
    ]
    resources = ["*"] # these actions do not support resource-level scoping
  }

  statement {
    sid = "AlarmHistory"
    actions = [
      "cloudwatch:DescribeAlarmHistory",
      "cloudwatch:DescribeAlarms",
    ]
    resources = ["arn:${local.partition}:cloudwatch:${local.region}:${local.account_id}:alarm:*"]
  }

  dynamic "statement" {
    for_each = var.ecs_cluster != "" ? [1] : []
    content {
      sid     = "EcsDeploymentContext"
      actions = ["ecs:DescribeServices"]
      resources = [
        "arn:${local.partition}:ecs:${local.region}:${local.account_id}:service/${var.ecs_cluster}/*"
      ]
    }
  }

  dynamic "statement" {
    for_each = var.eks_cluster != "" ? [1] : []
    content {
      sid     = "EksClusterContext"
      actions = ["eks:DescribeCluster"]
      resources = [
        "arn:${local.partition}:eks:${local.region}:${local.account_id}:cluster/${var.eks_cluster}"
      ]
    }
  }
}

resource "aws_iam_policy" "context_read" {
  name   = "${local.name}-context-read"
  policy = data.aws_iam_policy_document.context_read.json
}

# Per-function CloudWatch Logs write access (instead of the broad managed
# AWSLambdaBasicExecutionRole policy).

data "aws_iam_policy_document" "collector_logging" {
  statement {
    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents",
    ]
    resources = ["${aws_cloudwatch_log_group.collector.arn}:*"]
  }
}

data "aws_iam_policy_document" "triage_logging" {
  statement {
    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents",
    ]
    resources = ["${aws_cloudwatch_log_group.triage.arn}:*"]
  }
}

# Collector role

resource "aws_iam_role" "collector" {
  name               = "${local.name}-collector"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

resource "aws_iam_role_policy" "collector_logging" {
  name   = "logging"
  role   = aws_iam_role.collector.id
  policy = data.aws_iam_policy_document.collector_logging.json
}

resource "aws_iam_role_policy_attachment" "collector_context_read" {
  role       = aws_iam_role.collector.name
  policy_arn = aws_iam_policy.context_read.arn
}

# Triage role: Bedrock invoke scoped to the configured model, DynamoDB write,
# SSM read for the Slack webhook, plus the shared context-read policy.

data "aws_iam_policy_document" "triage" {
  statement {
    sid       = "BedrockInvokeConfiguredModelOnly"
    actions   = ["bedrock:InvokeModel"]
    resources = local.bedrock_invoke_arns
  }

  statement {
    sid       = "IncidentTableWrite"
    actions   = ["dynamodb:PutItem"]
    resources = [aws_dynamodb_table.incidents.arn]
  }

  statement {
    sid       = "SlackWebhookParameterRead"
    actions   = ["ssm:GetParameter"]
    resources = [aws_ssm_parameter.slack_webhook.arn]
  }
}

resource "aws_iam_role" "triage" {
  name               = "${local.name}-triage"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

resource "aws_iam_role_policy" "triage_logging" {
  name   = "logging"
  role   = aws_iam_role.triage.id
  policy = data.aws_iam_policy_document.triage_logging.json
}

resource "aws_iam_role_policy" "triage" {
  name   = "triage"
  role   = aws_iam_role.triage.id
  policy = data.aws_iam_policy_document.triage.json
}

resource "aws_iam_role_policy_attachment" "triage_context_read" {
  role       = aws_iam_role.triage.name
  policy_arn = aws_iam_policy.context_read.arn
}

# Step Functions role

data "aws_iam_policy_document" "sfn" {
  statement {
    sid     = "InvokeWorkflowLambdas"
    actions = ["lambda:InvokeFunction"]
    resources = [
      aws_lambda_function.collector.arn,
      aws_lambda_function.triage.arn,
    ]
  }

  statement {
    sid = "WorkflowLogging"
    actions = [
      "logs:CreateLogDelivery",
      "logs:GetLogDelivery",
      "logs:UpdateLogDelivery",
      "logs:DeleteLogDelivery",
      "logs:ListLogDeliveries",
      "logs:PutResourcePolicy",
      "logs:DescribeResourcePolicies",
      "logs:DescribeLogGroups",
    ]
    resources = ["*"] # log-delivery actions do not support resource-level scoping
  }
}

resource "aws_iam_role" "sfn" {
  name               = "${local.name}-statemachine"
  assume_role_policy = data.aws_iam_policy_document.sfn_assume.json
}

resource "aws_iam_role_policy" "sfn" {
  name   = "workflow"
  role   = aws_iam_role.sfn.id
  policy = data.aws_iam_policy_document.sfn.json
}

# EventBridge role

data "aws_iam_policy_document" "events" {
  statement {
    sid       = "StartTriageExecution"
    actions   = ["states:StartExecution"]
    resources = [aws_sfn_state_machine.incident_triage.arn]
  }
}

resource "aws_iam_role" "events" {
  name               = "${local.name}-events"
  assume_role_policy = data.aws_iam_policy_document.events_assume.json
}

resource "aws_iam_role_policy" "events" {
  name   = "start-execution"
  role   = aws_iam_role.events.id
  policy = data.aws_iam_policy_document.events.json
}
