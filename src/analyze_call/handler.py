"""
Step 4. The LLM step: summary + key-information extraction + classification,
in one Bedrock call, returned as schema-validated JSON.

Three decisions worth defending:

1. ONE call, not three.
   The obvious design runs a summariser, then an extractor, then a classifier.
   That is 3x the input tokens for the same transcript and three chances to
   disagree with each other about what the call was about. A single
   tool-constrained call produces the prose note and every structured column
   together, from one reading. At 50k calls/day the token saving alone is the
   difference between a ~$3k/month and a ~$9k/month inference bill.

2. Tool use, not "reply in JSON".
   Bedrock's Converse API with toolChoice forces the model to emit arguments
   matching schema.ANALYSIS_SCHEMA. There is no JSON parsing to fail, no
   markdown fence to strip, and no category outside the taxonomy. The retry
   path below exists for throttling and validation, not for malformed JSON.

3. Temperature 0 and a pinned model id.
   Same transcript, same note. A bank's model risk management function needs a
   reproducible output and an auditable model version, both of which are
   written onto every record.

Cost control: MODEL_ID defaults to a small, fast model. A 10-minute call is
~1,800 input tokens and ~700 output tokens. The expensive model is reserved for
the review queue (ESCALATION_MODEL_ID), used only when the cheap model returns
low confidence or sets a compliance flag - roughly 5-10% of traffic. That
two-tier routing is where the unit economics of this system live.
"""

import json
import os
import time

from botocore.exceptions import ClientError

from common import prompts, schema
from common.taxonomy import subcategory_matches
from common.util import client, log_event, put_json

DATA_BUCKET = os.environ["DATA_BUCKET"]
MODEL_ID = os.environ["MODEL_ID"]
ESCALATION_MODEL_ID = os.environ.get("ESCALATION_MODEL_ID", "") or MODEL_ID
MAX_TOKENS = int(os.environ.get("MAX_TOKENS", "3000"))
CONFIDENCE_FLOOR = float(os.environ.get("CONFIDENCE_FLOOR", "0.6"))
ENABLE_ESCALATION = os.environ.get("ENABLE_ESCALATION", "true").lower() == "true"


def _invoke(model_id, system_prompt, user_message):
    br = client("bedrock-runtime")
    last_err = None
    for attempt in range(5):
        try:
            resp = br.converse(
                modelId=model_id,
                system=[{"text": system_prompt}],
                messages=[{"role": "user", "content": [{"text": user_message}]}],
                toolConfig=schema.TOOL_CONFIG,
                inferenceConfig={"temperature": 0.0, "maxTokens": MAX_TOKENS, "topP": 1.0},
            )
            return resp
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            last_err = e
            if code in ("ThrottlingException", "ModelTimeoutException", "ServiceUnavailableException",
                        "InternalServerException"):
                # Exponential backoff. Bedrock throttles hard during a burst and
                # the whole pipeline is asynchronous, so waiting is free.
                sleep = min(2 ** attempt, 16)
                log_event("bedrock_retry", code=code, attempt=attempt, sleep=sleep)
                time.sleep(sleep)
                continue
            raise
    raise last_err


def _extract_tool_args(resp):
    for block in resp["output"]["message"]["content"]:
        if "toolUse" in block and block["toolUse"]["name"] == schema.TOOL_NAME:
            return block["toolUse"]["input"]
    raise RuntimeError("model did not call the analysis tool")


def _validate(analysis):
    """
    Post-hoc checks the JSON schema cannot express. These do not reject the
    record - they annotate it, and route it to the human review queue. Silently
    dropping a call is worse than flagging an imperfect one.
    """
    issues = []

    if not subcategory_matches(analysis.get("primary_category", ""), analysis.get("primary_subcategory", "")):
        issues.append("subcategory_does_not_belong_to_category")

    if analysis.get("complaint_expressed") and not (analysis.get("complaint_quote") or "").strip():
        issues.append("complaint_without_quote")

    flags = [f for f in analysis.get("compliance_flags", []) if f != "none"]
    if flags and not analysis.get("needs_human_review"):
        # Any regulatory trigger gets human eyes regardless of what the model
        # thought about its own confidence.
        analysis["needs_human_review"] = True
        analysis["review_reason"] = (
            (analysis.get("review_reason") or "").strip() + " compliance flag present"
        ).strip()

    if float(analysis.get("confidence", 0)) < CONFIDENCE_FLOOR:
        analysis["needs_human_review"] = True
        analysis["review_reason"] = (
            (analysis.get("review_reason") or "").strip() + " low confidence"
        ).strip()

    summary = (analysis.get("summary") or "").strip()
    if len(summary.split()) < 15:
        issues.append("summary_too_short")

    analysis["validation_issues"] = issues
    if issues:
        analysis["needs_human_review"] = True
    return analysis


def _should_escalate(analysis):
    if not ENABLE_ESCALATION or ESCALATION_MODEL_ID == MODEL_ID:
        return False
    return bool(
        float(analysis.get("confidence", 1)) < CONFIDENCE_FLOOR
        or [f for f in analysis.get("compliance_flags", []) if f != "none"]
        or analysis.get("validation_issues")
    )


def handler(event, context):
    call_id = event["call_id"]
    prepared = event["prepared"]

    dialogue = (
        client("s3")
        .get_object(Bucket=DATA_BUCKET, Key=prepared["dialogue_s3_key"])["Body"]
        .read()
        .decode("utf-8")
    )

    metadata = {
        "call_id": call_id,
        "started_at": event.get("received_at") or event["transcription"].get("started_at"),
        "duration_seconds": prepared["metrics"]["duration_seconds"],
        "queue": event.get("queue", "unknown"),
        "agent_id": event.get("agent_id", "unknown"),
        "channel_layout": event.get("channel_layout", "unknown"),
        "language_code": event.get("language_code", "en-US"),
    }

    # A recording with nothing in it should not cost an LLM call. Silent calls,
    # wrong numbers and abandoned connections are a real share of any queue.
    if prepared["quality_hint"] == "unusable":
        analysis = {
            "summary": "The recording contains no usable speech. No customer interaction could be identified.",
            "reason_for_call": "Not stated; no usable audio.",
            "resolution_detail": "",
            "action_items": [],
            "primary_category": "other",
            "primary_subcategory": "test_or_silent_call",
            "secondary_categories": [],
            "products": ["unknown"],
            "resolution_status": "unresolved",
            "first_contact_resolution": False,
            "repeat_contact": False,
            "entities": {
                "amounts": [],
                "dates_mentioned": [],
                "merchants_or_organizations": [],
                "reference_numbers": [],
            },
            "customer_sentiment_overall": "neutral",
            "customer_sentiment_trend": "stable",
            "escalation_requested": False,
            "complaint_expressed": False,
            "complaint_quote": "",
            "agent_quality": {
                "greeting_and_identification": False,
                "verified_customer_identity": False,
                "empathy_1_to_5": 3,
                "resolution_clarity_1_to_5": 3,
                "set_clear_next_steps": False,
                "coaching_note": "",
            },
            "compliance_flags": ["none"],
            "vulnerability_indicators": ["none"],
            "confidence": 0.95,
            "needs_human_review": False,
            "review_reason": "",
            "transcript_quality": "unusable",
            "validation_issues": [],
        }
        usage = {"inputTokens": 0, "outputTokens": 0}
        model_used = "skipped_no_speech"
        latency_ms = 0
    else:
        user_message = prompts.build_user_message(metadata, dialogue)

        t0 = time.time()
        resp = _invoke(MODEL_ID, prompts.SYSTEM_PROMPT, user_message)
        analysis = _validate(_extract_tool_args(resp))
        usage = resp.get("usage", {})
        model_used = MODEL_ID
        latency_ms = int((time.time() - t0) * 1000)

        if _should_escalate(analysis):
            # Second pass on the stronger model. Only the hard 5-10% of calls
            # pay for this, which is the whole point of the tier.
            log_event("escalating_to_stronger_model", call_id=call_id,
                      confidence=analysis.get("confidence"),
                      flags=analysis.get("compliance_flags"))
            try:
                t1 = time.time()
                resp2 = _invoke(ESCALATION_MODEL_ID, prompts.SYSTEM_PROMPT, user_message)
                analysis2 = _validate(_extract_tool_args(resp2))
                u2 = resp2.get("usage", {})
                analysis = analysis2
                analysis["escalated"] = True
                usage = {
                    "inputTokens": usage.get("inputTokens", 0) + u2.get("inputTokens", 0),
                    "outputTokens": usage.get("outputTokens", 0) + u2.get("outputTokens", 0),
                }
                model_used = f"{MODEL_ID}+{ESCALATION_MODEL_ID}"
                latency_ms += int((time.time() - t1) * 1000)
            except Exception as e:  # never lose the first-pass result
                log_event("escalation_failed", call_id=call_id, error=str(e))

    analysis["_model"] = {
        "model_id": model_used,
        "prompt_version": prompts.PROMPT_VERSION,
        "schema_version": prompts.PROMPT_VERSION,
        "temperature": 0.0,
        "input_tokens": usage.get("inputTokens", 0),
        "output_tokens": usage.get("outputTokens", 0),
        "latency_ms": latency_ms,
    }

    put_json(DATA_BUCKET, f"analysis/{call_id}/analysis.json", analysis)

    log_event(
        "call_analyzed",
        call_id=call_id,
        category=analysis.get("primary_category"),
        subcategory=analysis.get("primary_subcategory"),
        sentiment=analysis.get("customer_sentiment_overall"),
        flags=analysis.get("compliance_flags"),
        confidence=analysis.get("confidence"),
        review=analysis.get("needs_human_review"),
        input_tokens=usage.get("inputTokens", 0),
        output_tokens=usage.get("outputTokens", 0),
        latency_ms=latency_ms,
    )

    out = dict(event)
    out["analysis_s3_key"] = f"analysis/{call_id}/analysis.json"
    # Keep the state payload small: only what PersistResults needs for routing.
    out["analysis_preview"] = {
        "primary_category": analysis.get("primary_category"),
        "needs_human_review": analysis.get("needs_human_review"),
        "compliance_flags": analysis.get("compliance_flags"),
    }
    return out
