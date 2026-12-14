###############################################################################
# Lambda. One deployment package, six handlers.
#
# Packaging one zip for all functions is deliberate: the shared code in
# src/common (taxonomy, schema, prompts) is the contract the whole pipeline
# agrees on, and there is exactly one copy of it. A taxonomy change cannot ship
# to the classifier but not the persister.
#
# The boto3 in the managed runtime lags the SDK by weeks to months. The Bedrock
# Converse API and its toolConfig need a recent boto3, so scripts/deploy.sh
# builds a layer with a pinned version rather than hoping. This is the single
# most common cause of "works in my notebook, fails in Lambda".
###############################################################################

data "archive_file" "app" {
  type        = "zip"
  source_dir  = "${path.module}/../src"
  output_path = "${path.module}/../build/app.zip"
  excludes    = ["**/__pycache__/**", "**/*.pyc"]
}

data "archive_file" "deps_layer" {
  type        = "zip"
  source_dir  = "${path.module}/../build/layer"
  output_path = "${path.module}/../build/layer.zip"
}

resource "aws_lambda_layer_version" "deps" {
  layer_name          = "${local.name}-deps"
  filename            = data.archive_file.deps_layer.output_path
  source_code_hash    = data.archive_file.deps_layer.output_base64sha256
  compatible_runtimes = ["python3.12"]
  description         = "Pinned boto3/botocore so Bedrock Converse + toolConfig are always available."
}

locals {
  runtime = "python3.12"

  common_env = {
    DATA_BUCKET      = aws_s3_bucket.data.id
    TABLE_NAME       = aws_dynamodb_table.calls.name
    LOG_LEVEL        = "INFO"
    POWERTOOLS_LOG   = "json"
    ALERT_TOPIC_ARN  = aws_sns_topic.alerts.arn
    COMPLIANCE_TOPIC_ARN = aws_sns_topic.compliance.arn
  }
}

resource "aws_cloudwatch_log_group" "lambda" {
  for_each          = toset(["start-transcription", "check-transcription", "prepare-transcript", "analyze-call", "persist-results", "api"])
  name              = "/aws/lambda/${local.name}-${each.key}"
  retention_in_days = var.log_retention_days
}

# ------------------------------------------------------------- 1. start job
resource "aws_lambda_function" "start_transcription" {
  function_name    = "${local.name}-start-transcription"
  role             = aws_iam_role.lambda.arn
  runtime          = local.runtime
  handler          = "start_transcription.handler.handler"
  filename         = data.archive_file.app.output_path
  source_code_hash = data.archive_file.app.output_base64sha256
  timeout          = 60
  memory_size      = 256
  layers           = [aws_lambda_layer_version.deps.arn]

  environment {
    variables = merge(local.common_env, {
      TRANSCRIBE_MODE                  = var.transcribe_mode
      AUDIO_LAYOUT                     = var.audio_layout
      LANGUAGE_CODE                    = var.language_code
      REDACTION_OUTPUT                 = var.redaction_output
      VOCABULARY_NAME                  = var.custom_vocabulary_name
      TRANSCRIBE_DATA_ACCESS_ROLE_ARN  = aws_iam_role.transcribe.arn
    })
  }

  depends_on = [aws_cloudwatch_log_group.lambda]
}

# ------------------------------------------------------------- 2. poll job
resource "aws_lambda_function" "check_transcription" {
  function_name    = "${local.name}-check-transcription"
  role             = aws_iam_role.lambda.arn
  runtime          = local.runtime
  handler          = "check_transcription.handler.handler"
  filename         = data.archive_file.app.output_path
  source_code_hash = data.archive_file.app.output_base64sha256
  timeout          = 30
  memory_size      = 256
  layers           = [aws_lambda_layer_version.deps.arn]

  environment {
    variables = merge(local.common_env, {
      MAX_POLL_ATTEMPTS = tostring(var.max_poll_attempts)
    })
  }

  depends_on = [aws_cloudwatch_log_group.lambda]
}

# ------------------------------------------------------- 3. prepare dialogue
resource "aws_lambda_function" "prepare_transcript" {
  function_name    = "${local.name}-prepare-transcript"
  role             = aws_iam_role.lambda.arn
  runtime          = local.runtime
  handler          = "prepare_transcript.handler.handler"
  filename         = data.archive_file.app.output_path
  source_code_hash = data.archive_file.app.output_base64sha256
  timeout          = 120
  memory_size      = var.lambda_memory_mb
  layers           = [aws_lambda_layer_version.deps.arn]

  environment {
    variables = local.common_env
  }

  depends_on = [aws_cloudwatch_log_group.lambda]
}

# ------------------------------------------------------------ 4. the LLM step
resource "aws_lambda_function" "analyze_call" {
  function_name    = "${local.name}-analyze-call"
  role             = aws_iam_role.lambda.arn
  runtime          = local.runtime
  handler          = "analyze_call.handler.handler"
  filename         = data.archive_file.app.output_path
  source_code_hash = data.archive_file.app.output_base64sha256
  timeout          = 300
  memory_size      = var.lambda_memory_mb
  layers           = [aws_lambda_layer_version.deps.arn]

  # The spend brake. Also keeps Bedrock from throttling the whole account when
  # a backlog drains all at once.
  reserved_concurrent_executions = var.reserved_concurrency

  environment {
    variables = merge(local.common_env, {
      MODEL_ID            = var.model_id
      ESCALATION_MODEL_ID = var.escalation_model_id
      ENABLE_ESCALATION   = tostring(var.enable_escalation)
      CONFIDENCE_FLOOR    = tostring(var.confidence_floor)
      MAX_TOKENS          = "3000"
    })
  }

  depends_on = [aws_cloudwatch_log_group.lambda]
}

# ---------------------------------------------------------------- 5. persist
resource "aws_lambda_function" "persist_results" {
  function_name    = "${local.name}-persist-results"
  role             = aws_iam_role.lambda.arn
  runtime          = local.runtime
  handler          = "persist_results.handler.handler"
  filename         = data.archive_file.app.output_path
  source_code_hash = data.archive_file.app.output_base64sha256
  timeout          = 120
  memory_size      = var.lambda_memory_mb
  layers           = [aws_lambda_layer_version.deps.arn]

  environment {
    variables = local.common_env
  }

  depends_on = [aws_cloudwatch_log_group.lambda]
}

# -------------------------------------------------------------------- 6. API
resource "random_password" "api_secret" {
  length  = 40
  special = false
}

resource "aws_lambda_function" "api" {
  function_name    = "${local.name}-api"
  role             = aws_iam_role.lambda.arn
  runtime          = local.runtime
  handler          = "api.handler.handler"
  filename         = data.archive_file.app.output_path
  source_code_hash = data.archive_file.app.output_base64sha256
  timeout          = 30
  memory_size      = 1024 # aggregation is CPU-bound; CPU scales with memory
  layers           = [aws_lambda_layer_version.deps.arn]

  environment {
    variables = merge(local.common_env, {
      API_SECRET  = random_password.api_secret.result
      CORS_ORIGIN = var.cors_origin
    })
  }

  depends_on = [aws_cloudwatch_log_group.lambda]
}

# Keep the generated API key somewhere retrievable without reading tfstate.
resource "aws_ssm_parameter" "api_secret" {
  name        = "/${local.name}/api-secret"
  description = "Shared secret for the CallInsight dashboard API (x-api-key header)."
  type        = "SecureString"
  value       = random_password.api_secret.result
}
