"""
Read/write API behind the dashboard and the agent review screen.

Routes
  GET  /health
  GET  /metrics?from=&to=            aggregate KPIs for the management dashboard
  GET  /calls?from=&to=&category=&review=&limit=
  GET  /calls/{call_id}              full record incl. the dialogue text
  POST /calls/{call_id}/review       agent accepts or edits the generated note

Auth is a shared secret in the x-api-key header, checked in constant time. That
is honest demo-grade auth and nothing more: it keeps a public URL from being
world-readable while you are testing. For anything real, put Cognito or an IAM
authorizer in front of this and delete the secret check - see
docs/ARCHITECTURE.md "What would have to change for production".

Aggregation strategy: metrics are computed by querying the date GSI for each day
in the range and folding in memory. That is correct and cheap up to a few
thousand calls per day and keeps the demo free of a warehouse dependency. Past
that, the dashboard should read a pre-aggregated table (or Athena over the
curated prefix) instead - the handler notes where that swap goes.
"""

import hmac
import json
import os
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

from boto3.dynamodb.conditions import Key

from common.taxonomy import PRIMARY_CATEGORIES
from common.util import client, from_dynamo, log_event, resource

TABLE_NAME = os.environ["TABLE_NAME"]
DATA_BUCKET = os.environ["DATA_BUCKET"]
API_SECRET = os.environ.get("API_SECRET", "")
MAX_DAYS = int(os.environ.get("MAX_RANGE_DAYS", "92"))

CORS = {
    "access-control-allow-origin": os.environ.get("CORS_ORIGIN", "*"),
    "access-control-allow-headers": "content-type,x-api-key",
    "access-control-allow-methods": "GET,POST,OPTIONS",
}


def _resp(status, body):
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json", **CORS},
        "body": json.dumps(body, default=str),
    }


def _authorized(headers):
    if not API_SECRET:
        return True
    supplied = (headers or {}).get("x-api-key", "")
    return hmac.compare_digest(supplied, API_SECRET)


def _date_range(qs):
    today = datetime.now(timezone.utc).date()
    try:
        end = date.fromisoformat(qs["to"]) if qs.get("to") else today
    except ValueError:
        end = today
    try:
        start = date.fromisoformat(qs["from"]) if qs.get("from") else end - timedelta(days=6)
    except ValueError:
        start = end - timedelta(days=6)
    if (end - start).days > MAX_DAYS:
        start = end - timedelta(days=MAX_DAYS)
    if start > end:
        start, end = end, start
    return start, end


def _scan_days(start, end, limit=5000):
    table = resource("dynamodb").Table(TABLE_NAME)
    items = []
    day = start
    while day <= end and len(items) < limit:
        resp = table.query(
            IndexName="gsi_date",
            KeyConditionExpression=Key("gsi_date_pk").eq(f"DATE#{day.isoformat()}"),
            ScanIndexForward=False,
            Limit=min(1000, limit - len(items)),
        )
        items.extend(resp.get("Items", []))
        while resp.get("LastEvaluatedKey") and len(items) < limit:
            resp = table.query(
                IndexName="gsi_date",
                KeyConditionExpression=Key("gsi_date_pk").eq(f"DATE#{day.isoformat()}"),
                ScanIndexForward=False,
                ExclusiveStartKey=resp["LastEvaluatedKey"],
                Limit=min(1000, limit - len(items)),
            )
            items.extend(resp.get("Items", []))
        day += timedelta(days=1)
    return [from_dynamo(i) for i in items]


# ----------------------------------------------------------------- metrics

def get_metrics(qs):
    start, end = _date_range(qs)
    rows = _scan_days(start, end)

    n = len(rows)
    if n == 0:
        return _resp(200, {"range": {"from": str(start), "to": str(end)}, "total_calls": 0, "empty": True})

    cat = Counter(r.get("primary_category") or "other" for r in rows)
    sub = Counter(
        f"{r.get('primary_category')}/{r.get('primary_subcategory')}" for r in rows
    )
    sent = Counter(r.get("sentiment") or "neutral" for r in rows)
    res = Counter(r.get("resolution_status") or "unresolved" for r in rows)
    prod = Counter(p for r in rows for p in (r.get("products") or []))
    flags = Counter(f for r in rows for f in (r.get("compliance_flags") or []))

    by_day = defaultdict(lambda: Counter())
    for r in rows:
        by_day[r.get("dt")][r.get("primary_category") or "other"] += 1

    durations = [r["duration_seconds"] for r in rows if r.get("duration_seconds")]
    empathy = [r["empathy_score"] for r in rows if r.get("empathy_score")]

    def pct(x):
        return round(100.0 * x / n, 1)

    # Week-over-week movement per category. This is the single most useful
    # number on a management dashboard: not "how many billing calls" but
    # "billing calls are up 40% since last week".
    span = (end - start).days + 1
    prev_start = start - timedelta(days=span)
    prev_rows = _scan_days(prev_start, start - timedelta(days=1)) if span <= 31 else []
    prev_cat = Counter(r.get("primary_category") or "other" for r in prev_rows)
    movement = []
    for c, count in cat.most_common():
        before = prev_cat.get(c, 0)
        delta_pct = None if before == 0 else round(100.0 * (count - before) / before, 1)
        movement.append({"category": c, "current": count, "previous": before, "change_pct": delta_pct})

    return _resp(
        200,
        {
            "range": {"from": str(start), "to": str(end), "days": span},
            "total_calls": n,
            "kpis": {
                "avg_duration_seconds": round(sum(durations) / len(durations), 1) if durations else None,
                "total_audio_hours": round(sum(durations) / 3600.0, 2) if durations else 0,
                "fcr_pct": pct(sum(1 for r in rows if r.get("first_contact_resolution"))),
                "escalation_pct": pct(sum(1 for r in rows if r.get("escalation_requested"))),
                "complaint_pct": pct(sum(1 for r in rows if r.get("complaint_expressed"))),
                "repeat_contact_pct": pct(sum(1 for r in rows if r.get("repeat_contact"))),
                "negative_sentiment_pct": pct(
                    sum(1 for r in rows if r.get("sentiment") in ("negative", "very_negative"))
                ),
                "needs_review_pct": pct(sum(1 for r in rows if r.get("needs_human_review"))),
                "avg_empathy": round(sum(empathy) / len(empathy), 2) if empathy else None,
                "compliance_flagged_calls": sum(
                    1 for r in rows if [f for f in (r.get("compliance_flags") or []) if f != "none"]
                ),
                "avg_llm_latency_ms": round(
                    sum(r.get("llm_latency_ms") or 0 for r in rows) / n, 0
                ),
                "total_input_tokens": sum(r.get("input_tokens") or 0 for r in rows),
                "total_output_tokens": sum(r.get("output_tokens") or 0 for r in rows),
            },
            "categories": [{"key": k, "count": v} for k, v in cat.most_common()],
            "subcategories": [{"key": k, "count": v} for k, v in sub.most_common(15)],
            "sentiment": [{"key": k, "count": sent.get(k, 0)} for k in
                          ["very_negative", "negative", "neutral", "positive", "very_positive"]],
            "resolution": [{"key": k, "count": v} for k, v in res.most_common()],
            "products": [{"key": k, "count": v} for k, v in prod.most_common(10)],
            "compliance": [{"key": k, "count": v} for k, v in flags.most_common() if k != "none"],
            "trend": [
                {
                    "dt": d,
                    "total": sum(by_day[d].values()),
                    **{c: by_day[d].get(c, 0) for c in PRIMARY_CATEGORIES},
                }
                for d in sorted(by_day)
            ],
            "movement": movement,
        },
    )


# ------------------------------------------------------------------- calls

def list_calls(qs):
    start, end = _date_range(qs)
    limit = min(int(qs.get("limit", "100")), 500)
    rows = _scan_days(start, end, limit=2000)

    if qs.get("category"):
        rows = [r for r in rows if r.get("primary_category") == qs["category"]]
    if qs.get("review") == "pending":
        rows = [r for r in rows if r.get("needs_human_review") and r.get("review_state") == "pending"]
    if qs.get("flagged") == "true":
        rows = [r for r in rows if [f for f in (r.get("compliance_flags") or []) if f != "none"]]

    rows.sort(key=lambda r: r.get("started_at") or "", reverse=True)
    slim = [
        {
            k: r.get(k)
            for k in (
                "call_id", "dt", "started_at", "agent_id", "queue", "duration_seconds",
                "primary_category", "primary_subcategory", "resolution_status", "sentiment",
                "escalation_requested", "complaint_expressed", "compliance_flags",
                "needs_human_review", "review_state", "confidence", "summary",
                "first_contact_resolution",
            )
        }
        for r in rows[:limit]
    ]
    return _resp(200, {"range": {"from": str(start), "to": str(end)}, "count": len(slim), "calls": slim})


def get_call(call_id):
    table = resource("dynamodb").Table(TABLE_NAME)
    item = table.get_item(Key={"pk": f"CALL#{call_id}", "sk": "ANALYSIS"}).get("Item")
    if not item:
        return _resp(404, {"error": "not found", "call_id": call_id})
    record = from_dynamo(item)
    record.pop("ttl", None)
    for k in ("pk", "sk", "gsi_date_pk", "gsi_date_sk", "gsi_review_pk", "gsi_review_sk"):
        record.pop(k, None)

    if record.get("dialogue_s3_key"):
        try:
            record["dialogue"] = (
                client("s3")
                .get_object(Bucket=DATA_BUCKET, Key=record["dialogue_s3_key"])["Body"]
                .read()
                .decode("utf-8")
            )
        except Exception:
            record["dialogue"] = None
    return _resp(200, record)


def post_review(call_id, body):
    """
    Human-in-the-loop. The agent accepts the note or edits it. The edit is
    stored in its own attribute; the model's original is never overwritten,
    because the gap between the two is the evaluation signal for the next
    prompt version.
    """
    payload = json.loads(body or "{}")
    edited = (payload.get("edited_summary") or "").strip()
    reviewer = (payload.get("reviewer") or "unknown")[:128]
    accept = bool(payload.get("accept", not edited))

    table = resource("dynamodb").Table(TABLE_NAME)
    try:
        table.update_item(
            Key={"pk": f"CALL#{call_id}", "sk": "ANALYSIS"},
            UpdateExpression=(
                "SET review_state = :s, edited_summary = :e, edited_by = :b, edited_at = :t"
            ),
            ExpressionAttributeValues={
                ":s": "accepted" if accept and not edited else "edited",
                ":e": edited or None,
                ":b": reviewer,
                ":t": datetime.now(timezone.utc).isoformat(),
            },
            ConditionExpression="attribute_exists(pk)",
        )
    except Exception as e:
        return _resp(404, {"error": "not found or not updatable", "detail": str(e)})

    log_event("review_recorded", call_id=call_id, reviewer=reviewer, edited=bool(edited))
    return _resp(200, {"call_id": call_id, "review_state": "edited" if edited else "accepted"})


# ------------------------------------------------------------------ router

def handler(event, context):
    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    path = event.get("rawPath", "/")
    qs = event.get("queryStringParameters") or {}
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}

    if method == "OPTIONS":
        return {"statusCode": 204, "headers": CORS, "body": ""}

    if path.rstrip("/") in ("/health", ""):
        return _resp(200, {"ok": True, "service": "callinsight-api"})

    if not _authorized(headers):
        return _resp(401, {"error": "unauthorized"})

    try:
        parts = [p for p in path.split("/") if p]
        if method == "GET" and parts == ["metrics"]:
            return get_metrics(qs)
        if method == "GET" and parts == ["calls"]:
            return list_calls(qs)
        if method == "GET" and len(parts) == 2 and parts[0] == "calls":
            return get_call(parts[1])
        if method == "POST" and len(parts) == 3 and parts[0] == "calls" and parts[2] == "review":
            return post_review(parts[1], event.get("body"))
        return _resp(404, {"error": "no such route", "path": path, "method": method})
    except Exception as e:
        log_event("api_error", path=path, error=str(e))
        return _resp(500, {"error": "internal error", "detail": str(e)})
