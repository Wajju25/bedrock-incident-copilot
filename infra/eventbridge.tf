locals {
  alarm_event_detail = merge(
    { state = { value = ["ALARM"] } },
    var.alarm_name_prefix == "" ? {} : { alarmName = [{ prefix = var.alarm_name_prefix }] },
  )
}

resource "aws_cloudwatch_event_rule" "alarm_state_change" {
  name        = "${local.name}-alarm-to-triage"
  description = "Starts the incident-triage workflow when a CloudWatch alarm enters ALARM."

  event_pattern = jsonencode({
    source        = ["aws.cloudwatch"]
    "detail-type" = ["CloudWatch Alarm State Change"]
    detail        = local.alarm_event_detail
  })
}

resource "aws_cloudwatch_event_target" "start_triage" {
  rule     = aws_cloudwatch_event_rule.alarm_state_change.name
  arn      = aws_sfn_state_machine.incident_triage.arn
  role_arn = aws_iam_role.events.arn
}
