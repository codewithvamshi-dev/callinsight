###############################################################################
# Operations. Two SNS topics, four alarms, one CloudWatch dashboard, one budget.
#
# The budget is not decoration. The ask was "I have 200 credits" - so there is a
# hard notification at 50% and 80% of a configurable monthly figure, and the
# Bedrock Lambda has reserved concurrency capped. Those two together are what
# stops a mistake from eating the credits overnight.
###############################################################################

resource "aws_sns_topic" "alerts" {
  name = "${local.name}-alerts"
}

resource "aws_sns_topic" "compliance" {
  name = "${local.name}-compliance"
}

resource "aws_sns_topic_subscription" "alerts_email" {
  count     = var.alert_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

resource "aws_sns_topic_subscription" "compliance_email" {
  count     = (var.compliance_email != "" || var.alert_email != "") ? 1 : 0
  topic_arn = aws_sns_topic.compliance.arn
  protocol  = "email"
  endpoint  = var.compliance_email != "" ? var.compliance_email : var.alert_email
}

# --- alarms -----------------------------------------------------------------

resource "aws_cloudwatch_metric_alarm" "pipeline_failures" {
  alarm_name          = "${local.name}-pipeline-failures"
  comparison_operator = "GreaterThanOrEqualToThreshold"
  evaluation_periods  = 1
  threshold           = 1
  period              = 300
  statistic           = "Sum"
  namespace           = "AWS/States"
  metric_name         = "ExecutionsFailed"
  dimensions          = { StateMachineArn = aws_sfn_state_machine.pipeline.arn }
  alarm_description   = "A call recording failed to process end to end."
  alarm_actions       = [aws_sns_topic.alerts.arn]
  treat_missing_data  = "notBreaching"
}

# This is the SLA alarm. The requirement was a summary within 2-5 minutes of the
# call ending, so p90 execution time crossing 5 minutes is the thing to watch,
# not average latency.
resource "aws_cloudwatch_metric_alarm" "sla_breach" {
  alarm_name          = "${local.name}-sla-p90-over-5min"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 2
  threshold           = 300000 # milliseconds
  period              = 300
  extended_statistic  = "p90"
  namespace           = "AWS/States"
  metric_name         = "ExecutionTime"
  dimensions          = { StateMachineArn = aws_sfn_state_machine.pipeline.arn }
  alarm_description   = "p90 end-to-end processing time has crossed the 5 minute SLA."
  alarm_actions       = [aws_sns_topic.alerts.arn]
  treat_missing_data  = "notBreaching"
}

resource "aws_cloudwatch_metric_alarm" "dlq_not_empty" {
  alarm_name          = "${local.name}-event-dlq-not-empty"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 1
  threshold           = 0
  period              = 300
  statistic           = "Maximum"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = aws_sqs_queue.dlq.name }
  alarm_description   = "An S3 upload event never reached the pipeline. Those calls have no summary."
  alarm_actions       = [aws_sns_topic.alerts.arn]
  treat_missing_data  = "notBreaching"
}

resource "aws_cloudwatch_metric_alarm" "bedrock_errors" {
  alarm_name          = "${local.name}-analyze-call-errors"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 1
  threshold           = 3
  period              = 300
  statistic           = "Sum"
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.analyze_call.function_name }
  alarm_actions       = [aws_sns_topic.alerts.arn]
  treat_missing_data  = "notBreaching"
}

# --- dashboard --------------------------------------------------------------

resource "aws_cloudwatch_dashboard" "ops" {
  dashboard_name = "${local.name}-ops"
  dashboard_body = jsonencode({
    widgets = [
      {
        type = "metric", x = 0, y = 0, width = 12, height = 6,
        properties = {
          title  = "Calls processed / failed"
          region = var.aws_region
          metrics = [
            ["AWS/States", "ExecutionsSucceeded", "StateMachineArn", aws_sfn_state_machine.pipeline.arn, { stat = "Sum", label = "succeeded" }],
            ["AWS/States", "ExecutionsFailed", "StateMachineArn", aws_sfn_state_machine.pipeline.arn, { stat = "Sum", label = "failed" }],
          ]
          period = 300
          view   = "timeSeries"
        }
      },
      {
        type = "metric", x = 12, y = 0, width = 12, height = 6,
        properties = {
          title  = "End-to-end latency (SLA = 300s)"
          region = var.aws_region
          metrics = [
            ["AWS/States", "ExecutionTime", "StateMachineArn", aws_sfn_state_machine.pipeline.arn, { stat = "p50", label = "p50" }],
            ["AWS/States", "ExecutionTime", "StateMachineArn", aws_sfn_state_machine.pipeline.arn, { stat = "p90", label = "p90" }],
            ["AWS/States", "ExecutionTime", "StateMachineArn", aws_sfn_state_machine.pipeline.arn, { stat = "Maximum", label = "max" }],
          ]
          period = 300
          view   = "timeSeries"
          yAxis  = { left = { label = "ms" } }
          annotations = {
            horizontal = [{ value = 300000, label = "5 min SLA", color = "#d13212" }]
          }
        }
      },
      {
        type = "metric", x = 0, y = 6, width = 12, height = 6,
        properties = {
          title  = "Lambda duration by step"
          region = var.aws_region
          metrics = [
            for f in [
              aws_lambda_function.start_transcription.function_name,
              aws_lambda_function.prepare_transcript.function_name,
              aws_lambda_function.analyze_call.function_name,
              aws_lambda_function.persist_results.function_name,
            ] : ["AWS/Lambda", "Duration", "FunctionName", f, { stat = "Average" }]
          ]
          period = 300
          view   = "timeSeries"
        }
      },
      {
        type = "log", x = 12, y = 6, width = 12, height = 6,
        properties = {
          title  = "Token spend and category mix (last 3h)"
          region = var.aws_region
          query = join("", [
            "SOURCE '/aws/lambda/${aws_lambda_function.analyze_call.function_name}'",
            " | fields @timestamp, category, confidence, input_tokens, output_tokens",
            " | filter msg = 'call_analyzed'",
            " | stats count() as calls, sum(input_tokens) as in_tok, sum(output_tokens) as out_tok by category",
            " | sort calls desc"
          ])
          view = "table"
        }
      }
    ]
  })
}

# --- cost guard -------------------------------------------------------------

variable "monthly_budget_usd" {
  description = "Notifies at 50% / 80% / 100%. Set this well under your credit balance."
  type        = number
  default     = 40
}

resource "aws_budgets_budget" "monthly" {
  name         = "${local.name}-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  # Deliberately account-wide rather than tag-filtered: cost allocation tags
  # take up to 24h to activate, and when you are spending a fixed credit
  # balance you want to know about ALL spend, not just this project's.

  dynamic "notification" {
    for_each = [50, 80, 100]
    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value
      threshold_type             = "PERCENTAGE"
      notification_type          = "ACTUAL"
      subscriber_sns_topic_arns  = [aws_sns_topic.alerts.arn]
    }
  }
}

resource "aws_sns_topic_policy" "alerts" {
  arn = aws_sns_topic.alerts.arn
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect    = "Allow"
        Principal = { Service = ["cloudwatch.amazonaws.com", "budgets.amazonaws.com", "states.amazonaws.com"] }
        Action    = "SNS:Publish"
        Resource  = aws_sns_topic.alerts.arn
      },
      {
        Effect    = "Allow"
        Principal = { AWS = local.account_id }
        Action = ["SNS:Publish", "SNS:Subscribe", "SNS:GetTopicAttributes", "SNS:SetTopicAttributes"]
        Resource = aws_sns_topic.alerts.arn
      }
    ]
  })
}
