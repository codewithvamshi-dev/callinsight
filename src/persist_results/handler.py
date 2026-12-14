"""
Step 5. Land the result in two places, for two different consumers.

HOT PATH - DynamoDB
    The agent needs the wrap-up note within seconds of the pipeline finishing,
    and the review queue needs single-digit-millisecond lookups by call id.
    Written with three access patterns in mind:
      pk = CALL#<call_id>, sk = ANALYSIS          -> fetch one call
      GSI gsi_date:   pk = DATE#<yyyy-mm-dd>      -> everything on a day
      GSI gsi_review: pk = REVIEW#<yes|no>        -> the human review queue
    Keeping the dashboard off this table is deliberate: a dashboard that scans
    DynamoDB is a dashboard that gets expensive the day someone picks a
    90-day range.

COLD PATH - S3 curated + Glue/Athena
    One flat JSON record per call under curated/dt=YYYY-MM-DD/. Partition
    projection on dt means Athena needs no crawler and no partition
    maintenance. This is what the management dashboard aggregates over, and
    what BI (QuickSight, Power BI, Tableau) points at. Columnar conversion to
    Parquet is a one-line Glue job once volume justifies it; at 50k/day it does.

Flattening happens here, not in the model's schema, because the warehouse wants
scalar columns and the LLM should not be asked to think about table shape.
"""

import json
import os
import time
from datetime import datetime, timezone

from common.util import client, get_json, log_event, put_json, resource, to_dynamo

DATA_BUCKET = os.environ["DATA_BUCKET"]
TABLE_NAME = os.environ["TABLE_NAME"]
ALERT_TOPIC_ARN = os.environ.get("ALERT_TOPIC_ARN", "")
COMPLIANCE_TOPIC_ARN = os.environ.get("COMPLIANCE_TOPIC_ARN", "")


def _flat_record(call_id, event, analysis):
    prepared = event.get("prepared", {})
    metrics = prepared.get("metrics", {})
    aq = analysis.get("agent_quality", {})
    ent = analysis.get("entities", {})
    flags = [f for f in analysis.get("compliance_flags", []) if f != "none"]
    vulns = [v for v in analysis.get("vulnerability_indicators", []) if v != "none"]

    started = event.get("received_at") or datetime.now(timezone.utc).isoformat()
    dt = started[:10]

    return {
        "call_id": call_id,
        "dt": dt,
        "processed_at": datetime.now(timezone.utc).isoformat(),
        "started_at": started,
        "agent_id": event.get("agent_id", "unknown"),
        "queue": event.get("queue", "unknown"),
        "language_code": event.get("language_code", "en-US"),
        "audio_s3_uri": event.get("media_uri"),
        "transcript_uri": event.get("transcription", {}).get("transcript_uri"),
        "dialogue_s3_key": prepared.get("dialogue_s3_key"),

        "duration_seconds": metrics.get("duration_seconds"),
        "agent_talk_seconds": metrics.get("agent_talk_seconds"),
        "customer_talk_seconds": metrics.get("customer_talk_seconds"),
        "silence_seconds": metrics.get("silence_seconds"),
        "agent_talk_ratio": metrics.get("agent_talk_ratio"),
        "turn_count": prepared.get("turn_count"),
        "word_count": prepared.get("word_count"),

        "summary": analysis.get("summary"),
        "reason_for_call": analysis.get("reason_for_call"),
        "resolution_detail": analysis.get("resolution_detail"),
        "action_item_count": len(analysis.get("action_items", [])),
        "action_items": analysis.get("action_items", []),

        "primary_category": analysis.get("primary_category"),
        "primary_subcategory": analysis.get("primary_subcategory"),
        "secondary_categories": analysis.get("secondary_categories", []),
        "products": analysis.get("products", []),
        "resolution_status": analysis.get("resolution_status"),
        "first_contact_resolution": analysis.get("first_contact_resolution"),
        "repeat_contact": analysis.get("repeat_contact"),

        "sentiment": analysis.get("customer_sentiment_overall"),
        "sentiment_trend": analysis.get("customer_sentiment_trend"),
        "escalation_requested": analysis.get("escalation_requested"),
        "complaint_expressed": analysis.get("complaint_expressed"),
        "complaint_quote": analysis.get("complaint_quote"),

        "empathy_score": aq.get("empathy_1_to_5"),
        "resolution_clarity_score": aq.get("resolution_clarity_1_to_5"),
        "identity_verified": aq.get("verified_customer_identity"),
        "set_clear_next_steps": aq.get("set_clear_next_steps"),
        "coaching_note": aq.get("coaching_note"),

        "compliance_flags": flags,
        "compliance_flag_count": len(flags),
        "vulnerability_indicators": vulns,

        "amounts": ent.get("amounts", []),
        "merchants": ent.get("merchants_or_organizations", []),
        "reference_numbers": ent.get("reference_numbers", []),

        "transcript_quality": analysis.get("transcript_quality"),
        "confidence": analysis.get("confidence"),
        "needs_human_review": analysis.get("needs_human_review"),
        "review_reason": analysis.get("review_reason"),
        "validation_issues": analysis.get("validation_issues", []),
        "escalated_to_stronger_model": bool(analysis.get("escalated")),

        "model_id": analysis.get("_model", {}).get("model_id"),
        "prompt_version": analysis.get("_model", {}).get("prompt_version"),
        "input_tokens": analysis.get("_model", {}).get("input_tokens"),
        "output_tokens": analysis.get("_model", {}).get("output_tokens"),
        "llm_latency_ms": analysis.get("_model", {}).get("latency_ms"),

        # Human-in-the-loop fields. The agent reviews the generated note and
        # edits it; the edit is stored beside the original, never over it. The
        # delta between the two is the only honest measure of whether this
        # system is any good, and it is free training/eval data.
        "review_state": "pending" if analysis.get("needs_human_review") else "auto_accepted",
        "edited_summary": None,
        "edited_by": None,
        "edited_at": None,
    }


def handler(event, context):
    call_id = event["call_id"]
    analysis = get_json(DATA_BUCKET, event["analysis_s3_key"])
    record = _flat_record(call_id, event, analysis)

    # --- hot path: DynamoDB
    table = resource("dynamodb").Table(TABLE_NAME)
    item = to_dynamo(dict(record))
    item["pk"] = f"CALL#{call_id}"
    item["sk"] = "ANALYSIS"
    item["gsi_date_pk"] = f"DATE#{record['dt']}"
    item["gsi_date_sk"] = f"{record['started_at']}#{call_id}"
    item["gsi_review_pk"] = f"REVIEW#{'yes' if record['needs_human_review'] else 'no'}"
    item["gsi_review_sk"] = f"{record['processed_at']}#{call_id}"
    # 400 day TTL. Retention is a compliance decision, not a default; see
    # docs/ARCHITECTURE.md "Retention and legal hold".
    item["ttl"] = int(time.time()) + 400 * 86400
    table.put_item(Item=item)

    # --- cold path: curated JSON for Athena / BI.
    # One JSON object per line, one object per file here for simplicity; a
    # Firehose in front of this would batch many calls per file, which is what
    # you want at 50k/day (small-file overhead dominates otherwise).
    curated_key = f"curated/dt={record['dt']}/{call_id}.json"
    client("s3").put_object(
        Bucket=DATA_BUCKET,
        Key=curated_key,
        Body=(json.dumps(record, default=str) + "\n").encode("utf-8"),
        ContentType="application/json",
    )

    # --- compliance fan-out. A regulatory trigger does not wait for someone to
    # open a dashboard; it notifies, because several of these flags start a clock.
    flags = record["compliance_flags"]
    if flags and COMPLIANCE_TOPIC_ARN:
        client("sns").publish(
            TopicArn=COMPLIANCE_TOPIC_ARN,
            Subject=f"[CallInsight] compliance flag on {call_id}",
            Message=json.dumps(
                {
                    "call_id": call_id,
                    "flags": flags,
                    "category": record["primary_category"],
                    "complaint": record["complaint_expressed"],
                    "complaint_quote": record["complaint_quote"],
                    "summary": record["summary"],
                    "confidence": record["confidence"],
                },
                default=str,
                indent=2,
            ),
        )

    put_json(DATA_BUCKET, f"records/{call_id}/record.json", record)

    log_event(
        "call_persisted",
        call_id=call_id,
        dt=record["dt"],
        category=record["primary_category"],
        review_state=record["review_state"],
        curated_key=curated_key,
    )

    return {
        "call_id": call_id,
        "dt": record["dt"],
        "primary_category": record["primary_category"],
        "needs_human_review": record["needs_human_review"],
        "curated_key": curated_key,
        "status": "DONE",
    }
