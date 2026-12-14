###############################################################################
# The pipeline: EventBridge -> Step Functions -> five Lambdas
#
# Why Step Functions and not one big Lambda:
#   * Transcribe is asynchronous and can take minutes. A Lambda that waits is a
#     Lambda you pay for while it sleeps, and it dies at 15 minutes.
#   * Each step retries independently, with its own backoff. A Bedrock throttle
#     does not re-run transcription, which is the expensive part.
#   * Every execution is a visual, inspectable record of what happened to one
#     call - which is the first thing anyone asks for when a summary looks wrong.
#   * Standard workflow, ~$0.025 per 1,000 state transitions. At 8 transitions
#     per call and 50k calls/day that is about $10/day. Express workflows are
#     cheaper but cap at 5 minutes, which the Transcribe wait can exceed.
###############################################################################

resource "aws_cloudwatch_log_group" "sfn" {
  name              = "/aws/vendedlogs/states/${local.name}-pipeline"
  retention_in_days = var.log_retention_days
}

resource "aws_sfn_state_machine" "pipeline" {
  name     = "${local.name}-pipeline"
  role_arn = aws_iam_role.sfn.arn
  type     = "STANDARD"

  logging_configuration {
    log_destination        = "${aws_cloudwatch_log_group.sfn.arn}:*"
    include_execution_data = false # transcripts contain customer speech; keep them out of logs
    level                  = "ERROR"
  }

  tracing_configuration {
    enabled = false
  }

  definition = jsonencode({
    Comment = "CallInsight: ingest recording -> transcribe -> summarise/extract/classify -> persist"
    StartAt = "StartTranscription"
    States = {

      StartTranscription = {
        Type     = "Task"
        Resource = aws_lambda_function.start_transcription.arn
        Retry = [{
          ErrorEquals = ["Lambda.ServiceException", "Lambda.AWSLambdaException",
            "Lambda.SdkClientException", "Lambda.TooManyRequestsException",
          "States.TaskFailed"]
          IntervalSeconds = 5
          MaxAttempts     = 4
          BackoffRate     = 2.0
        }]
        Catch = [{
          ErrorEquals = ["States.ALL"]
          ResultPath  = "$.error"
          Next        = "HandleFailure"
        }]
        Next = "WaitForTranscription"
      }

      # 20s is a reasonable first wait: a 10 minute call usually transcribes in
      # 40-90 seconds, so most calls clear in 3-5 polls.
      WaitForTranscription = {
        Type    = "Wait"
        Seconds = 20
        Next    = "CheckTranscription"
      }

      CheckTranscription = {
        Type     = "Task"
        Resource = aws_lambda_function.check_transcription.arn
        Retry = [{
          ErrorEquals     = ["States.TaskFailed"]
          IntervalSeconds = 10
          MaxAttempts     = 3
          BackoffRate     = 2.0
        }]
        Catch = [{
          ErrorEquals = ["States.ALL"]
          ResultPath  = "$.error"
          Next        = "HandleFailure"
        }]
        Next = "TranscriptionDone"
      }

      TranscriptionDone = {
        Type = "Choice"
        Choices = [
          {
            Variable     = "$.transcription.status"
            StringEquals = "COMPLETED"
            Next         = "PrepareTranscript"
          },
          {
            Variable     = "$.transcription.status"
            StringEquals = "FAILED"
            Next         = "HandleFailure"
          }
        ]
        Default = "WaitForTranscription"
      }

      PrepareTranscript = {
        Type     = "Task"
        Resource = aws_lambda_function.prepare_transcript.arn
        Retry = [{
          ErrorEquals     = ["States.TaskFailed"]
          IntervalSeconds = 5
          MaxAttempts     = 3
          BackoffRate     = 2.0
        }]
        Catch = [{
          ErrorEquals = ["States.ALL"]
          ResultPath  = "$.error"
          Next        = "HandleFailure"
        }]
        Next = "AnalyzeCall"
      }

      AnalyzeCall = {
        Type     = "Task"
        Resource = aws_lambda_function.analyze_call.arn
        # Longer, more patient backoff here: Bedrock throttling is the expected
        # failure mode at volume and this work is asynchronous, so waiting is
        # always better than failing.
        Retry = [
          {
            ErrorEquals     = ["Lambda.TooManyRequestsException", "ThrottlingException"]
            IntervalSeconds = 30
            MaxAttempts     = 6
            BackoffRate     = 2.0
          },
          {
            ErrorEquals     = ["States.TaskFailed"]
            IntervalSeconds = 15
            MaxAttempts     = 3
            BackoffRate     = 2.0
          }
        ]
        Catch = [{
          ErrorEquals = ["States.ALL"]
          ResultPath  = "$.error"
          Next        = "HandleFailure"
        }]
        Next = "PersistResults"
      }

      PersistResults = {
        Type     = "Task"
        Resource = aws_lambda_function.persist_results.arn
        Retry = [{
          ErrorEquals     = ["States.TaskFailed"]
          IntervalSeconds = 5
          MaxAttempts     = 4
          BackoffRate     = 2.0
        }]
        Catch = [{
          ErrorEquals = ["States.ALL"]
          ResultPath  = "$.error"
          Next        = "HandleFailure"
        }]
        Next = "Done"
      }

      Done = { Type = "Succeed" }

      # A failed call must be visible, not silent. The agent still needs to
      # write their note by hand, and someone needs to know the pipeline
      # dropped one.
      HandleFailure = {
        Type     = "Task"
        Resource = "arn:aws:states:::sns:publish"
        Parameters = {
          TopicArn = aws_sns_topic.alerts.arn
          Subject  = "[CallInsight] pipeline failure"
          "Message.$" = "States.JsonToString($)"
        }
        ResultPath = null
        Next       = "Failed"
      }

      Failed = {
        Type  = "Fail"
        Error = "CallInsightPipelineFailed"
        Cause = "See the SNS alert and the execution history for the failing step."
      }
    }
  })
}

###############################################################################
# EventBridge: a new object under audio/ starts one execution
###############################################################################

resource "aws_sqs_queue" "dlq" {
  name                      = "${local.name}-event-dlq"
  message_retention_seconds = 1209600 # 14 days
  sqs_managed_sse_enabled   = true
}

resource "aws_cloudwatch_event_rule" "audio_uploaded" {
  name        = "${local.name}-audio-uploaded"
  description = "New call recording landed in S3 -> run the CallInsight pipeline"

  event_pattern = jsonencode({
    source        = ["aws.s3"]
    "detail-type" = ["Object Created"]
    detail = {
      bucket = { name = [aws_s3_bucket.data.id] }
      object = {
        key = [
          { prefix = "audio/" }
        ]
      }
    }
  })
}

resource "aws_cloudwatch_event_target" "to_sfn" {
  rule     = aws_cloudwatch_event_rule.audio_uploaded.name
  arn      = aws_sfn_state_machine.pipeline.arn
  role_arn = aws_iam_role.events.arn

  # Reshape the S3 event into the small, explicit input the pipeline expects.
  # Doing this here rather than in the first Lambda means the state machine's
  # input is readable in the console, which matters when you are debugging one
  # specific call.
  input_transformer {
    input_paths = {
      bucket = "$.detail.bucket.name"
      key    = "$.detail.object.key"
      size   = "$.detail.object.size"
      time   = "$.time"
    }
    input_template = <<-EOT
      {
        "bucket": "<bucket>",
        "key": "<key>",
        "size": <size>,
        "received_at": "<time>"
      }
    EOT
  }

  retry_policy {
    maximum_event_age_in_seconds = 3600
    maximum_retry_attempts       = 4
  }

  dead_letter_config {
    arn = aws_sqs_queue.dlq.arn
  }
}

resource "aws_sqs_queue_policy" "dlq" {
  queue_url = aws_sqs_queue.dlq.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "events.amazonaws.com" }
      Action    = "sqs:SendMessage"
      Resource  = aws_sqs_queue.dlq.arn
      Condition = {
        ArnEquals = { "aws:SourceArn" = aws_cloudwatch_event_rule.audio_uploaded.arn }
      }
    }]
  })
}
