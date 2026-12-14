###############################################################################
# Glue catalogue + Athena over the curated prefix.
#
# This is the cold path and the one that actually scales. The dashboard API
# aggregates DynamoDB because that is cheap and immediate at demo volume; at
# 50k calls/day you point QuickSight, Power BI or Tableau here instead and the
# API only ever serves single-call lookups.
#
# Partition projection (the projection.* table properties) means:
#   * no Glue crawler, no schedule, no crawler cost
#   * no ALTER TABLE ADD PARTITION after every day rolls over
#   * Athena computes the partition list from the date range in your WHERE
#     clause, so a 7-day query reads 7 prefixes rather than listing the bucket
# This is the single highest-leverage Athena setting most teams never turn on.
#
# Nested fields (action_items, amounts, entities) are intentionally not declared
# here. The JSON SerDe ignores undeclared keys, and nested structs make every
# BI tool's life harder. They live in the record JSON and in DynamoDB for the
# agent screen, which is where anyone actually reads them.
###############################################################################

locals {
  curated_columns = [
    { name = "call_id", type = "string" },
    { name = "processed_at", type = "string" },
    { name = "started_at", type = "string" },
    { name = "agent_id", type = "string" },
    { name = "queue", type = "string" },
    { name = "language_code", type = "string" },

    { name = "duration_seconds", type = "double" },
    { name = "agent_talk_seconds", type = "double" },
    { name = "customer_talk_seconds", type = "double" },
    { name = "silence_seconds", type = "double" },
    { name = "agent_talk_ratio", type = "double" },
    { name = "turn_count", type = "int" },
    { name = "word_count", type = "int" },

    { name = "summary", type = "string" },
    { name = "reason_for_call", type = "string" },
    { name = "resolution_detail", type = "string" },
    { name = "action_item_count", type = "int" },

    { name = "primary_category", type = "string" },
    { name = "primary_subcategory", type = "string" },
    { name = "secondary_categories", type = "array<string>" },
    { name = "products", type = "array<string>" },
    { name = "resolution_status", type = "string" },
    { name = "first_contact_resolution", type = "boolean" },
    { name = "repeat_contact", type = "boolean" },

    { name = "sentiment", type = "string" },
    { name = "sentiment_trend", type = "string" },
    { name = "escalation_requested", type = "boolean" },
    { name = "complaint_expressed", type = "boolean" },

    { name = "empathy_score", type = "int" },
    { name = "resolution_clarity_score", type = "int" },
    { name = "identity_verified", type = "boolean" },
    { name = "set_clear_next_steps", type = "boolean" },
    { name = "coaching_note", type = "string" },

    { name = "compliance_flags", type = "array<string>" },
    { name = "compliance_flag_count", type = "int" },
    { name = "vulnerability_indicators", type = "array<string>" },
    { name = "merchants", type = "array<string>" },

    { name = "transcript_quality", type = "string" },
    { name = "confidence", type = "double" },
    { name = "needs_human_review", type = "boolean" },
    { name = "review_reason", type = "string" },
    { name = "review_state", type = "string" },
    { name = "escalated_to_stronger_model", type = "boolean" },

    { name = "model_id", type = "string" },
    { name = "prompt_version", type = "string" },
    { name = "input_tokens", type = "int" },
    { name = "output_tokens", type = "int" },
    { name = "llm_latency_ms", type = "int" },
  ]
}

resource "aws_glue_catalog_database" "db" {
  name        = replace("${local.name}_analytics", "-", "_")
  description = "CallInsight curated call analysis records"
}

resource "aws_glue_catalog_table" "calls" {
  name          = "call_analysis"
  database_name = aws_glue_catalog_database.db.name
  table_type    = "EXTERNAL_TABLE"

  parameters = {
    classification                 = "json"
    "projection.enabled"           = "true"
    "projection.dt.type"           = "date"
    "projection.dt.format"         = "yyyy-MM-dd"
    "projection.dt.range"          = "2026-01-01,NOW"
    "projection.dt.interval"       = "1"
    "projection.dt.interval.unit"  = "DAYS"
    "storage.location.template"    = "s3://${aws_s3_bucket.data.id}/curated/dt=$${dt}/"
  }

  partition_keys {
    name = "dt"
    type = "string"
  }

  storage_descriptor {
    location      = "s3://${aws_s3_bucket.data.id}/curated/"
    input_format  = "org.apache.hadoop.mapred.TextInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"

    ser_de_info {
      serialization_library = "org.openx.data.jsonserde.JsonSerDe"
      parameters = {
        "ignore.malformed.json" = "true"
        "dots.in.keys"          = "false"
      }
    }

    dynamic "columns" {
      for_each = local.curated_columns
      content {
        name = columns.value.name
        type = columns.value.type
      }
    }
  }
}

# Athena needs somewhere to write results.
resource "aws_athena_workgroup" "wg" {
  name = "${local.name}-wg"

  configuration {
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true

    result_configuration {
      output_location = "s3://${aws_s3_bucket.data.id}/athena-results/"
      encryption_configuration {
        encryption_option = "SSE_S3"
      }
    }

    # Hard cap on bytes scanned per query. With 200 credits you do not want a
    # SELECT * without a dt filter.
    bytes_scanned_cutoff_per_query = 1073741824 # 1 GB
  }

  force_destroy = true
}
