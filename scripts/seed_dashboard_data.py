#!/usr/bin/env python3
"""
Fill DynamoDB and the curated S3 prefix with plausible historical records so the
management dashboard has something to show, without transcribing a single
minute of audio.

Why this exists: the dashboard's whole point is a trend over weeks. Twelve real
test calls give you one bar. This writes a few hundred records across the last
N days, with weekday/weekend volume, a believable category mix, and a
deliberate billing-fee spike in the last few days so the "movement" panel has
something to find.

These rows are clearly marked synthetic (agent_id SEED-*, model_id "seeded")
so they can be deleted with one query and are never mistaken for real output.

Usage
  python3 scripts/seed_dashboard_data.py --days 28
  python3 scripts/seed_dashboard_data.py --days 28 --calls-per-day 40
  python3 scripts/seed_dashboard_data.py --delete        # remove seeded rows
"""

import argparse
import json
import os
import pathlib
import random
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from common.taxonomy import SUBCATEGORIES  # noqa: E402

# Weights taken from the shape of a real US retail bank queue: cards and
# payments dominate, fraud is a smaller share with far higher cost per call.
CATEGORY_WEIGHTS = {
    "card_services": 18,
    "payments_and_transfers": 16,
    "billing_and_fees": 14,
    "account_servicing": 12,
    "digital_banking_support": 11,
    "fraud_and_disputes": 9,
    "loans_and_credit": 7,
    "deposits_and_withdrawals": 5,
    "statements_and_documents": 3,
    "collections_and_hardship": 2,
    "branch_and_atm": 2,
    "new_account_and_onboarding": 1,
    "closure_and_retention": 1,
    "other": 1,
}

SENTIMENT_BY_CATEGORY = {
    "fraud_and_disputes": ["negative", "very_negative", "negative", "neutral"],
    "billing_and_fees": ["negative", "negative", "neutral", "neutral"],
    "collections_and_hardship": ["negative", "neutral", "positive"],
    "closure_and_retention": ["negative", "neutral"],
}
DEFAULT_SENTIMENT = ["neutral", "neutral", "positive", "negative", "positive"]

FLAGS_BY_CATEGORY = {
    "fraud_and_disputes": ["reg_e_unauthorized_eft_claim"],
    "billing_and_fees": ["reg_z_billing_error_notice"],
    "collections_and_hardship": ["hardship_or_loss_mitigation_request"],
}

PRODUCTS_BY_CATEGORY = {
    "card_services": ["debit_card", "credit_card"],
    "payments_and_transfers": ["zelle", "checking"],
    "billing_and_fees": ["checking", "credit_card"],
    "fraud_and_disputes": ["debit_card", "credit_card", "checking"],
    "loans_and_credit": ["mortgage", "auto_loan", "personal_loan"],
    "digital_banking_support": ["online_or_mobile_banking"],
}

SUMMARY_TEMPLATES = {
    "card_services": "The customer called about their {product} and the agent completed the request on the call. A replacement was ordered where needed and delivery timeframes were confirmed.",
    "payments_and_transfers": "The customer called about a transfer that had not reached the recipient. The agent traced the payment, explained the timing, and set expectations for resolution.",
    "billing_and_fees": "The customer queried a fee they had not expected. The agent explained how the charge arose and, where eligible, requested a courtesy adjustment.",
    "account_servicing": "The customer asked for a change to their account details. The agent verified identity, made the update, and confirmed when it takes effect.",
    "digital_banking_support": "The customer could not complete an action in online or mobile banking. The agent identified the cause and walked them through a resolution.",
    "fraud_and_disputes": "The customer reported transactions they did not recognise. The agent blocked the card, filed a claim, and explained the provisional credit timeline.",
    "loans_and_credit": "The customer had a question about their loan servicing. The agent reviewed the account, explained the change, and confirmed the next statement amount.",
    "deposits_and_withdrawals": "The customer asked about funds availability on a recent deposit. The agent explained the hold and when the money becomes available.",
    "statements_and_documents": "The customer requested documentation. The agent arranged delivery and confirmed the timeframe.",
    "collections_and_hardship": "The customer explained they are unable to meet their current payment. The agent discussed available assistance and began an application.",
    "branch_and_atm": "The customer had a question about a branch or ATM. The agent provided the information and logged any follow-up required.",
    "new_account_and_onboarding": "The customer enquired about opening a new product. The agent explained eligibility and the next steps.",
    "closure_and_retention": "The customer asked to close a product. The agent explored the reason and presented alternatives before confirming the outcome.",
    "other": "The customer's reason for calling did not map to an established category. The agent captured the detail for review.",
}


def pick(weights):
    keys = list(weights)
    return random.choices(keys, weights=[weights[k] for k in keys], k=1)[0]


def build_record(call_id, when, category):
    sub = random.choice(SUBCATEGORIES[category])
    products = PRODUCTS_BY_CATEGORY.get(category, ["checking", "unknown"])
    product = random.choice(products)
    sentiment = random.choice(SENTIMENT_BY_CATEGORY.get(category, DEFAULT_SENTIMENT))
    duration = round(random.gauss(600, 220))
    duration = max(45, min(duration, 2400))
    agent_talk = round(duration * random.uniform(0.42, 0.62), 1)
    cust_talk = round(duration * random.uniform(0.25, 0.45), 1)
    flags = []
    if category in FLAGS_BY_CATEGORY and random.random() < 0.55:
        flags = FLAGS_BY_CATEGORY[category]
    complaint = sentiment in ("negative", "very_negative") and random.random() < 0.22
    if complaint:
        flags = list(set(flags + ["cfpb_reportable_complaint"]))
    escalated = complaint or (sentiment == "very_negative" and random.random() < 0.4)
    fcr = (not escalated) and random.random() < 0.72
    confidence = round(random.uniform(0.62, 0.97), 2)
    review = bool(flags) or confidence < 0.7

    return {
        "call_id": call_id,
        "dt": when.strftime("%Y-%m-%d"),
        "processed_at": (when + timedelta(minutes=3)).isoformat(),
        "started_at": when.isoformat(),
        "agent_id": f"SEED-{random.randint(1000, 1060)}",
        "queue": random.choice(
            ["retail-deposits", "card-services", "fraud", "digital-support",
             "mortgage-servicing", "collections", "general"]
        ),
        "language_code": "en-US" if random.random() > 0.08 else "es-US",
        "duration_seconds": float(duration),
        "agent_talk_seconds": agent_talk,
        "customer_talk_seconds": cust_talk,
        "silence_seconds": round(max(0.0, duration - agent_talk - cust_talk), 1),
        "agent_talk_ratio": round(agent_talk / duration, 3),
        "turn_count": random.randint(8, 34),
        "word_count": int(duration * 2.3),
        "summary": SUMMARY_TEMPLATES[category].format(product=product.replace("_", " ")),
        "reason_for_call": f"Customer called regarding {sub.replace('_', ' ')}.",
        "resolution_detail": "The agent confirmed next steps before ending the call.",
        "action_item_count": random.randint(0, 3),
        "action_items": [],
        "primary_category": category,
        "primary_subcategory": sub,
        "secondary_categories": (
            [pick(CATEGORY_WEIGHTS)] if random.random() < 0.22 else []
        ),
        "products": [product],
        "resolution_status": (
            "escalated" if escalated else
            "resolved_on_call" if fcr else
            random.choice(["pending_bank_action", "pending_customer_action", "follow_up_scheduled"])
        ),
        "first_contact_resolution": fcr,
        "repeat_contact": random.random() < 0.18,
        "sentiment": sentiment,
        "sentiment_trend": random.choice(["improved", "stable", "stable", "worsened"]),
        "escalation_requested": escalated,
        "complaint_expressed": complaint,
        "complaint_quote": "This is not acceptable service." if complaint else "",
        "empathy_score": random.randint(3, 5),
        "resolution_clarity_score": random.randint(3, 5),
        "identity_verified": random.random() > 0.04,
        "set_clear_next_steps": random.random() > 0.15,
        "coaching_note": "",
        "compliance_flags": flags,
        "compliance_flag_count": len(flags),
        "vulnerability_indicators": (
            ["financial_hardship"] if category == "collections_and_hardship" else []
        ),
        "amounts": [],
        "merchants": [],
        "reference_numbers": [],
        "transcript_quality": random.choice(["good", "good", "good", "fair"]),
        "confidence": confidence,
        "needs_human_review": review,
        "review_reason": "compliance flag present" if flags else ("low confidence" if review else ""),
        "validation_issues": [],
        "escalated_to_stronger_model": review and random.random() < 0.6,
        "model_id": "seeded",
        "prompt_version": "seeded",
        "input_tokens": random.randint(1200, 2600),
        "output_tokens": random.randint(450, 900),
        "llm_latency_ms": random.randint(1800, 6500),
        "review_state": "pending" if review else "auto_accepted",
        "edited_summary": None,
        "edited_by": None,
        "edited_at": None,
    }


def to_dynamo(obj):
    if isinstance(obj, float):
        return Decimal(str(round(obj, 6)))
    if isinstance(obj, dict):
        return {k: to_dynamo(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [to_dynamo(v) for v in obj]
    return obj


def tf_output(name):
    try:
        return subprocess.check_output(
            ["terraform", "-chdir=infra", "output", "-raw", name], text=True
        ).strip()
    except Exception:
        return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=28)
    ap.add_argument("--calls-per-day", type=int, default=30)
    ap.add_argument("--table", default=os.environ.get("TABLE_NAME", ""))
    ap.add_argument("--bucket", default=os.environ.get("DATA_BUCKET", ""))
    ap.add_argument("--region", default=os.environ.get("AWS_REGION", "us-east-1"))
    ap.add_argument("--no-s3", action="store_true", help="DynamoDB only, skip the curated prefix")
    ap.add_argument("--delete", action="store_true", help="remove previously seeded rows")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    random.seed(args.seed)
    table_name = args.table or tf_output("dynamodb_table")
    bucket = args.bucket or tf_output("data_bucket")
    if not table_name:
        sys.exit("Could not determine the table name. Pass --table or set TABLE_NAME.")

    ddb = boto3.resource("dynamodb", region_name=args.region)
    table = ddb.Table(table_name)
    s3 = boto3.client("s3", region_name=args.region)

    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)

    if args.delete:
        removed = 0
        for d in range(args.days + 2):
            day = (today - timedelta(days=d)).strftime("%Y-%m-%d")
            resp = table.query(
                IndexName="gsi_date",
                KeyConditionExpression=Key("gsi_date_pk").eq(f"DATE#{day}"),
            )
            for item in resp.get("Items", []):
                if str(item.get("model_id")) == "seeded":
                    table.delete_item(Key={"pk": item["pk"], "sk": item["sk"]})
                    removed += 1
        print(f"deleted {removed} seeded rows")
        return

    written = 0
    with table.batch_writer() as batch:
        for d in range(args.days, -1, -1):
            day = today - timedelta(days=d)
            weekday = day.weekday()
            # Contact centres are not flat. Monday is the peak, weekends are ~25%.
            factor = {0: 1.35, 1: 1.1, 2: 1.0, 3: 1.0, 4: 1.15, 5: 0.35, 6: 0.22}[weekday]
            n = max(1, int(args.calls_per_day * factor * random.uniform(0.85, 1.15)))

            weights = dict(CATEGORY_WEIGHTS)
            # A deliberate spike so the week-over-week movement panel has a
            # story: billing complaints climbing over the last four days, as a
            # fee change would look in real life.
            if d <= 4:
                weights["billing_and_fees"] = int(weights["billing_and_fees"] * 2.6)

            for i in range(n):
                when = day + timedelta(
                    hours=random.choices(
                        range(7, 20),
                        weights=[2, 5, 9, 11, 10, 8, 9, 11, 10, 7, 4, 2, 1],
                        k=1,
                    )[0],
                    minutes=random.randint(0, 59),
                )
                category = pick(weights)
                call_id = f"SEED-{day.strftime('%Y%m%d')}-{i:04d}"
                rec = build_record(call_id, when, category)

                item = to_dynamo(dict(rec))
                item["pk"] = f"CALL#{call_id}"
                item["sk"] = "ANALYSIS"
                item["gsi_date_pk"] = f"DATE#{rec['dt']}"
                item["gsi_date_sk"] = f"{rec['started_at']}#{call_id}"
                item["gsi_review_pk"] = f"REVIEW#{'yes' if rec['needs_human_review'] else 'no'}"
                item["gsi_review_sk"] = f"{rec['processed_at']}#{call_id}"
                batch.put_item(Item=item)

                if bucket and not args.no_s3:
                    s3.put_object(
                        Bucket=bucket,
                        Key=f"curated/dt={rec['dt']}/{call_id}.json",
                        Body=(json.dumps(rec, default=str) + "\n").encode(),
                        ContentType="application/json",
                    )
                written += 1
            print(f"  {day.strftime('%Y-%m-%d')} ({day.strftime('%a')})  {n} calls")

    print(f"\nwrote {written} synthetic records to {table_name}")
    if bucket and not args.no_s3:
        print(f"and to s3://{bucket}/curated/ for Athena")
    print("\nOpen the dashboard, or check the API:")
    print("  curl -s -H \"x-api-key: $(terraform -chdir=infra output -raw api_key)\" \\")
    print("    \"$(terraform -chdir=infra output -raw api_base_url)/metrics?from="
          f"{(today - timedelta(days=args.days)).strftime('%Y-%m-%d')}\" | jq '.kpis'")


if __name__ == "__main__":
    main()
