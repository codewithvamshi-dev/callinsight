output "data_bucket" {
  description = "Upload call recordings to s3://<this>/audio/<yyyy-mm-dd>/<CALL-ID>.wav"
  value       = aws_s3_bucket.data.id
}

output "audio_upload_prefix" {
  value = "s3://${aws_s3_bucket.data.id}/audio/"
}

output "state_machine_arn" {
  value = aws_sfn_state_machine.pipeline.arn
}

output "state_machine_console_url" {
  description = "Watch a call go through the pipeline here."
  value       = "https://${var.aws_region}.console.aws.amazon.com/states/home?region=${var.aws_region}#/statemachines/view/${aws_sfn_state_machine.pipeline.arn}"
}

output "dynamodb_table" {
  value = aws_dynamodb_table.calls.name
}

output "api_base_url" {
  description = "Paste this into the dashboard's setup screen."
  value       = aws_apigatewayv2_stage.default.invoke_url
}

output "api_key" {
  description = "x-api-key header value for the dashboard. terraform output -raw api_key"
  value       = random_password.api_secret.result
  sensitive   = true
}

output "api_key_ssm_parameter" {
  description = "Same key, retrievable later without tfstate."
  value       = aws_ssm_parameter.api_secret.name
}

output "athena_database" {
  value = aws_glue_catalog_database.db.name
}

output "athena_workgroup" {
  value = aws_athena_workgroup.wg.name
}

output "ops_dashboard_url" {
  value = "https://${var.aws_region}.console.aws.amazon.com/cloudwatch/home?region=${var.aws_region}#dashboards/dashboard/${aws_cloudwatch_dashboard.ops.dashboard_name}"
}

output "alerts_topic_arn" {
  value = aws_sns_topic.alerts.arn
}

output "compliance_topic_arn" {
  value = aws_sns_topic.compliance.arn
}

output "configured_models" {
  value = {
    first_pass   = var.model_id
    escalation   = var.enable_escalation ? var.escalation_model_id : "(disabled)"
    transcribe   = var.transcribe_mode
    audio_layout = var.audio_layout
  }
}

output "next_steps" {
  value = <<-EOT

    1. Confirm the SNS email subscription in your inbox (if you set alert_email).
    2. Generate and upload test calls:
         python3 scripts/generate_test_calls.py --count 12 --upload
    3. Watch an execution:
         ${aws_sfn_state_machine.pipeline.arn}
    4. Open the dashboard and paste in:
         API URL: ${aws_apigatewayv2_stage.default.invoke_url}
         API key: terraform -chdir=infra output -raw api_key
    5. Tear it all down when you are done:
         ./scripts/teardown.sh
  EOT
}
