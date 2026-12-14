###############################################################################
# S3 - one bucket, four prefixes, each with its own lifecycle
#
#   audio/<yyyy-mm-dd>/<CALL-ID>.wav   raw recordings (the pipeline trigger)
#   transcripts/<call_id>/             Transcribe output (redacted)
#   dialogue/<call_id>/                clean speaker-attributed text for the LLM
#   analysis/<call_id>/                raw LLM output, exactly as returned
#   records/<call_id>/                 the flattened record
#   curated/dt=YYYY-MM-DD/             the analytics partition Athena reads
#
# One bucket rather than five keeps IAM, encryption and lifecycle in one place.
# Separate buckets only earn their keep when different prefixes need genuinely
# different access control - which is the case in production for the
# unredacted transcript, and only then.
###############################################################################

resource "aws_s3_bucket" "data" {
  bucket        = local.data_bucket_name
  force_destroy = true # demo convenience. Remove this in anything real.
}

resource "aws_s3_bucket_public_access_block" "data" {
  bucket                  = aws_s3_bucket.data.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "data" {
  bucket = aws_s3_bucket.data.id
  rule {
    apply_server_side_encryption_by_default {
      # SSE-S3 keeps the demo simple and free. For production, swap in a
      # customer-managed KMS key so that key access is an auditable, revocable
      # control separate from bucket policy - and remember to grant that key to
      # the Lambda role, the Transcribe service role and anyone reading the
      # curated prefix from Athena.
      sse_algorithm = "AES256"
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_versioning" "data" {
  bucket = aws_s3_bucket.data.id
  versioning_configuration {
    status = "Enabled"
  }
}

# Every object created here goes to EventBridge, which is how the pipeline is
# triggered. EventBridge rather than a direct S3 -> Lambda notification because
# it gives you filtering, archive/replay, multiple independent consumers and a
# dead-letter queue without touching the bucket config again.
resource "aws_s3_bucket_notification" "data" {
  bucket      = aws_s3_bucket.data.id
  eventbridge = true
}

resource "aws_s3_bucket_lifecycle_configuration" "data" {
  bucket = aws_s3_bucket.data.id

  rule {
    id     = "raw-audio"
    status = "Enabled"
    filter { prefix = "audio/" }

    dynamic "expiration" {
      for_each = var.audio_retention_days > 0 ? [1] : []
      content { days = var.audio_retention_days }
    }

    # No STANDARD_IA transition on audio: S3 requires at least 30 days before an
    # IA transition, and with a 30 day expiry there is nothing left to tier. If
    # you set audio_retention_days = 0 (keep forever), add a transition at 30
    # days here - audio is never re-read after transcription, so IA is free money.

    noncurrent_version_expiration { noncurrent_days = 7 }
    abort_incomplete_multipart_upload { days_after_initiation = 3 }
  }

  rule {
    id     = "transcripts-and-dialogue"
    status = "Enabled"
    filter { prefix = "transcripts/" }
    expiration { days = var.transcript_retention_days }
    noncurrent_version_expiration { noncurrent_days = 7 }
  }

  rule {
    id     = "dialogue"
    status = "Enabled"
    filter { prefix = "dialogue/" }
    expiration { days = var.transcript_retention_days }
    noncurrent_version_expiration { noncurrent_days = 7 }
  }

  # curated/ and analysis/ are deliberately NOT expired here. They are small,
  # they are what the business queries, and their retention is a compliance
  # decision rather than a storage-cost one.
  rule {
    id     = "curated-tiering"
    status = "Enabled"
    filter { prefix = "curated/" }
    transition {
      days          = 90
      storage_class = "STANDARD_IA"
    }
  }
}

# TLS-only. Cheap to add, always asked about in a security review.
resource "aws_s3_bucket_policy" "data" {
  bucket = aws_s3_bucket.data.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource = [
        aws_s3_bucket.data.arn,
        "${aws_s3_bucket.data.arn}/*",
      ]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.data]
}

###############################################################################
# DynamoDB - the hot path
#
#   pk = CALL#<call_id>, sk = ANALYSIS     fetch one call  (agent screen)
#   gsi_date   DATE#<yyyy-mm-dd>           all calls on a day
#   gsi_review REVIEW#yes | REVIEW#no      the human review queue
#
# On-demand billing: call volume in a contact centre is spiky by the hour and
# provisioned capacity on a demo is just a way to pay for nothing.
###############################################################################

resource "aws_dynamodb_table" "calls" {
  name         = "${local.name}-calls"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"

  attribute {
    name = "pk"
    type = "S"
  }
  attribute {
    name = "sk"
    type = "S"
  }
  attribute {
    name = "gsi_date_pk"
    type = "S"
  }
  attribute {
    name = "gsi_date_sk"
    type = "S"
  }
  attribute {
    name = "gsi_review_pk"
    type = "S"
  }
  attribute {
    name = "gsi_review_sk"
    type = "S"
  }

  global_secondary_index {
    name            = "gsi_date"
    hash_key        = "gsi_date_pk"
    range_key       = "gsi_date_sk"
    projection_type = "ALL"
  }

  global_secondary_index {
    name            = "gsi_review"
    hash_key        = "gsi_review_pk"
    range_key       = "gsi_review_sk"
    projection_type = "ALL"
  }

  ttl {
    attribute_name = "ttl"
    enabled        = true
  }

  point_in_time_recovery {
    enabled = true
  }

  server_side_encryption {
    enabled = true
  }
}
