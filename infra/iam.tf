###############################################################################
# IAM. Least privilege, scoped to this project's bucket, table, topics and
# the two model ids actually used. Nothing here grants s3:* or bedrock:*.
###############################################################################

data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda" {
  name               = "${local.name}-lambda"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

resource "aws_iam_role_policy_attachment" "lambda_basic" {
  role       = aws_iam_role.lambda.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# Bedrock model ARNs. Inference profile ids (the "us." prefix) need both the
# profile ARN and the underlying foundation-model ARNs in every region the
# profile can route to - that is the single most common reason a Bedrock call
# fails with AccessDenied after everything else looks right.
locals {
  model_ids = distinct([var.model_id, var.escalation_model_id])

  bedrock_resources = flatten([
    for m in local.model_ids : concat(
      [
        "arn:aws:bedrock:${var.aws_region}:${local.account_id}:inference-profile/${m}",
        "arn:aws:bedrock:${var.aws_region}::foundation-model/${replace(m, "/^(us|eu|apac)\\./", "")}",
      ],
      [
        for r in ["us-east-1", "us-east-2", "us-west-2"] :
        "arn:aws:bedrock:${r}::foundation-model/${replace(m, "/^(us|eu|apac)\\./", "")}"
      ]
    )
  ])
}

data "aws_iam_policy_document" "lambda_inline" {
  # ---- S3: this bucket only
  statement {
    sid    = "BucketObjects"
    effect = "Allow"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject",
      "s3:GetObjectVersion",
    ]
    resources = ["${aws_s3_bucket.data.arn}/*"]
  }

  statement {
    sid       = "BucketList"
    effect    = "Allow"
    actions   = ["s3:ListBucket", "s3:GetBucketLocation"]
    resources = [aws_s3_bucket.data.arn]
  }

  # ---- Transcribe. Standard jobs run under the caller's permissions, which is
  # why the Lambda role (not a service role) needs the S3 grants above.
  statement {
    sid    = "Transcribe"
    effect = "Allow"
    actions = [
      "transcribe:StartTranscriptionJob",
      "transcribe:GetTranscriptionJob",
      "transcribe:StartCallAnalyticsJob",
      "transcribe:GetCallAnalyticsJob",
      "transcribe:ListTranscriptionJobs",
    ]
    resources = ["*"] # Transcribe jobs are not nameable in the resource ARN at start time
  }

  # Needed only in call_analytics mode, where Transcribe assumes its own role.
  statement {
    sid       = "PassTranscribeRole"
    effect    = "Allow"
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.transcribe.arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["transcribe.amazonaws.com"]
    }
  }

  # ---- Bedrock: only the models this stack is configured to use
  statement {
    sid    = "BedrockInvoke"
    effect = "Allow"
    actions = [
      "bedrock:InvokeModel",
      "bedrock:InvokeModelWithResponseStream",
      "bedrock:Converse",
      "bedrock:ConverseStream",
    ]
    resources = local.bedrock_resources
  }

  # ---- DynamoDB: this table and its indexes
  statement {
    sid    = "Dynamo"
    effect = "Allow"
    actions = [
      "dynamodb:PutItem",
      "dynamodb:GetItem",
      "dynamodb:UpdateItem",
      "dynamodb:Query",
    ]
    resources = [
      aws_dynamodb_table.calls.arn,
      "${aws_dynamodb_table.calls.arn}/index/*",
    ]
  }

  # ---- SNS
  statement {
    sid       = "Notify"
    effect    = "Allow"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alerts.arn, aws_sns_topic.compliance.arn]
  }
}

resource "aws_iam_role_policy" "lambda_inline" {
  name   = "${local.name}-lambda-inline"
  role   = aws_iam_role.lambda.id
  policy = data.aws_iam_policy_document.lambda_inline.json
}

###############################################################################
# Transcribe service role (call_analytics mode)
###############################################################################

data "aws_iam_policy_document" "transcribe_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["transcribe.amazonaws.com"]
    }
    # Confused-deputy guard: this role can only be assumed on behalf of this account.
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "transcribe" {
  name               = "${local.name}-transcribe"
  assume_role_policy = data.aws_iam_policy_document.transcribe_assume.json
}

resource "aws_iam_role_policy" "transcribe" {
  name = "${local.name}-transcribe-s3"
  role = aws_iam_role.transcribe.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject"]
        Resource = ["${aws_s3_bucket.data.arn}/*"]
      },
      {
        Effect   = "Allow"
        Action   = ["s3:ListBucket"]
        Resource = [aws_s3_bucket.data.arn]
      }
    ]
  })
}

###############################################################################
# Step Functions role
###############################################################################

data "aws_iam_policy_document" "sfn_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["states.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "sfn" {
  name               = "${local.name}-sfn"
  assume_role_policy = data.aws_iam_policy_document.sfn_assume.json
}

resource "aws_iam_role_policy" "sfn" {
  name = "${local.name}-sfn-inline"
  role = aws_iam_role.sfn.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = ["lambda:InvokeFunction"]
        Resource = [
          for f in [
            aws_lambda_function.start_transcription,
            aws_lambda_function.check_transcription,
            aws_lambda_function.prepare_transcript,
            aws_lambda_function.analyze_call,
            aws_lambda_function.persist_results,
          ] : "${f.arn}:*"
        ]
      },
      {
        Effect = "Allow"
        Action = ["lambda:InvokeFunction"]
        Resource = [
          aws_lambda_function.start_transcription.arn,
          aws_lambda_function.check_transcription.arn,
          aws_lambda_function.prepare_transcript.arn,
          aws_lambda_function.analyze_call.arn,
          aws_lambda_function.persist_results.arn,
        ]
      },
      {
        Effect   = "Allow"
        Action   = ["sns:Publish"]
        Resource = [aws_sns_topic.alerts.arn]
      },
      {
        Effect = "Allow"
        Action = [
          "logs:CreateLogDelivery",
          "logs:GetLogDelivery",
          "logs:UpdateLogDelivery",
          "logs:DeleteLogDelivery",
          "logs:ListLogDeliveries",
          "logs:PutResourcePolicy",
          "logs:DescribeResourcePolicies",
          "logs:DescribeLogGroups",
        ]
        Resource = ["*"]
      }
    ]
  })
}

###############################################################################
# EventBridge role (S3 object created -> start a state machine execution)
###############################################################################

data "aws_iam_policy_document" "events_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "events" {
  name               = "${local.name}-events"
  assume_role_policy = data.aws_iam_policy_document.events_assume.json
}

resource "aws_iam_role_policy" "events" {
  name = "${local.name}-events-inline"
  role = aws_iam_role.events.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["states:StartExecution"]
        Resource = [aws_sfn_state_machine.pipeline.arn]
      },
      {
        Effect   = "Allow"
        Action   = ["sqs:SendMessage"]
        Resource = [aws_sqs_queue.dlq.arn]
      }
    ]
  })
}
