resource "aws_cloudwatch_log_group" "sfn" {
  name              = "/aws/states/${local.name}"
  retention_in_days = var.log_retention_days
}

resource "aws_sfn_state_machine" "incident_triage" {
  name     = "${local.name}-incident-triage"
  role_arn = aws_iam_role.sfn.arn

  definition = templatefile("${path.module}/../statemachine/incident-triage.asl.json", {
    CollectorFunctionArn = aws_lambda_function.collector.arn
    TriageFunctionArn    = aws_lambda_function.triage.arn
  })

  logging_configuration {
    log_destination        = "${aws_cloudwatch_log_group.sfn.arn}:*"
    include_execution_data = true
    level                  = "ERROR"
  }
}
