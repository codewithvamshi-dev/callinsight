#!/usr/bin/env python3
"""
Run only the LLM step, locally, against a transcript. No audio, no Transcribe,
no Step Functions.

This is the loop you will actually live in while tuning the prompt and the
schema: a change to src/common/prompts.py is testable in four seconds and about
a tenth of a cent, instead of a five minute round trip through the whole
pipeline. Use the pipeline to prove the plumbing; use this to improve the output.

Usage
  python3 scripts/analyze_local.py --call CALL-0005
  python3 scripts/analyze_local.py --file my_transcript.txt
  python3 scripts/analyze_local.py --call CALL-0002 --model us.anthropic.claude-sonnet-4-20250514-v1:0
  python3 scripts/analyze_local.py --all --csv out.csv     # batch, for eyeballing consistency
"""

import argparse
import csv
import json
import os
import pathlib
import sys
import time

import boto3

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from common import prompts, schema  # noqa: E402
from call_scripts import CALLS  # noqa: E402

DEFAULT_MODEL = os.environ.get("MODEL_ID", "us.anthropic.claude-3-5-haiku-20241022-v1:0")


def dialogue_for(call):
    return "\n".join(f"{spk}: {text}" for spk, text in call["turns"])


def analyze(br, model_id, dialogue, metadata):
    t0 = time.time()
    resp = br.converse(
        modelId=model_id,
        system=[{"text": prompts.SYSTEM_PROMPT}],
        messages=[{"role": "user", "content": [{"text": prompts.build_user_message(metadata, dialogue)}]}],
        toolConfig=schema.TOOL_CONFIG,
        inferenceConfig={"temperature": 0.0, "maxTokens": 3000, "topP": 1.0},
    )
    elapsed = time.time() - t0
    for block in resp["output"]["message"]["content"]:
        if "toolUse" in block:
            return block["toolUse"]["input"], resp.get("usage", {}), elapsed
    raise SystemExit("the model did not call the tool - check toolChoice support for this model")


def show(call_id, a, usage, elapsed):
    print("=" * 78)
    print(f"{call_id}   {elapsed:.1f}s   "
          f"{usage.get('inputTokens', 0)} in / {usage.get('outputTokens', 0)} out tokens")
    print("=" * 78)
    print(f"\nSUMMARY\n{a['summary']}\n")
    print(f"REASON          {a['reason_for_call']}")
    print(f"CATEGORY        {a['primary_category']} / {a['primary_subcategory']}")
    if a.get("secondary_categories"):
        print(f"ALSO            {', '.join(a['secondary_categories'])}")
    print(f"PRODUCTS        {', '.join(a.get('products', []))}")
    print(f"RESOLUTION      {a['resolution_status']}   FCR={a['first_contact_resolution']}")
    print(f"SENTIMENT       {a['customer_sentiment_overall']} ({a['customer_sentiment_trend']})")
    print(f"ESCALATION      {a['escalation_requested']}   COMPLAINT={a['complaint_expressed']}")
    if a.get("complaint_quote"):
        print(f"  quote:        \"{a['complaint_quote']}\"")
    flags = [f for f in a.get("compliance_flags", []) if f != "none"]
    print(f"COMPLIANCE      {', '.join(flags) if flags else '-'}")
    vulns = [v for v in a.get("vulnerability_indicators", []) if v != "none"]
    if vulns:
        print(f"VULNERABILITY   {', '.join(vulns)}")
    if a.get("action_items"):
        print("ACTION ITEMS")
        for it in a["action_items"]:
            due = f" ({it['due']})" if it.get("due") else ""
            print(f"  [{it['owner']}] {it['description']}{due}")
    aq = a.get("agent_quality", {})
    print(f"AGENT           empathy {aq.get('empathy_1_to_5')}/5  "
          f"clarity {aq.get('resolution_clarity_1_to_5')}/5  "
          f"verified={aq.get('verified_customer_identity')}")
    if aq.get("coaching_note"):
        print(f"  coaching:     {aq['coaching_note']}")
    print(f"QUALITY         transcript={a['transcript_quality']}  "
          f"confidence={a['confidence']}  review={a['needs_human_review']}")
    if a.get("review_reason"):
        print(f"  reason:       {a['review_reason']}")
    print()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--call", help="a call id from scripts/call_scripts.py")
    ap.add_argument("--file", help="a transcript file; lines like 'AGENT: ...'")
    ap.add_argument("--all", action="store_true", help="run every built-in call")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--region", default=os.environ.get("AWS_REGION", "us-east-1"))
    ap.add_argument("--json", action="store_true", help="print raw JSON instead of the readable view")
    ap.add_argument("--csv", help="append one row per call to this CSV (for comparing prompt versions)")
    args = ap.parse_args()

    br = boto3.client("bedrock-runtime", region_name=args.region)

    jobs = []
    if args.file:
        jobs.append(("FILE", pathlib.Path(args.file).read_text()))
    elif args.all:
        jobs = [(c["id"], dialogue_for(c)) for c in CALLS]
    elif args.call:
        match = [c for c in CALLS if c["id"] == args.call]
        if not match:
            sys.exit(f"no such call: {args.call}. Available: {', '.join(c['id'] for c in CALLS)}")
        jobs.append((args.call, dialogue_for(match[0])))
    else:
        sys.exit("pass --call, --file or --all")

    rows, tot_in, tot_out = [], 0, 0
    for call_id, dialogue in jobs:
        a, usage, elapsed = analyze(
            br, args.model, dialogue,
            {"call_id": call_id, "duration_seconds": len(dialogue.split()) / 2.5},
        )
        tot_in += usage.get("inputTokens", 0)
        tot_out += usage.get("outputTokens", 0)
        if args.json:
            print(json.dumps(a, indent=2))
        else:
            show(call_id, a, usage, elapsed)
        rows.append({
            "call_id": call_id,
            "prompt_version": prompts.PROMPT_VERSION,
            "model": args.model,
            "category": a["primary_category"],
            "subcategory": a["primary_subcategory"],
            "resolution": a["resolution_status"],
            "sentiment": a["customer_sentiment_overall"],
            "complaint": a["complaint_expressed"],
            "flags": "|".join(f for f in a.get("compliance_flags", []) if f != "none"),
            "confidence": a["confidence"],
            "review": a["needs_human_review"],
            "summary": a["summary"],
        })

    if args.csv:
        path = pathlib.Path(args.csv)
        new = not path.exists()
        with path.open("a", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            if new:
                w.writeheader()
            w.writerows(rows)
        print(f"appended {len(rows)} rows to {path}")

    print(f"total {tot_in:,} input + {tot_out:,} output tokens across {len(jobs)} call(s)")


if __name__ == "__main__":
    main()
