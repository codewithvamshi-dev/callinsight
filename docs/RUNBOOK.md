# CallInsight — A to Z runbook

Everything from an empty AWS account to a working post-call AI pipeline with a
management dashboard, and back to an empty account again.

Budget assumption throughout: **you have about $200 of credits** and you want to
build, demo and keep this for a few weeks without burning them. Section 9 has
the numbers.

---

## 0. What you are building

```
   Call ends
      │
      ▼
 ┌──────────────┐   S3 Object Created
 │  S3  audio/  │ ─────────────────────► EventBridge rule
 └──────────────┘                              │
                                               ▼
                                    ┌─────────────────────┐
                                    │   Step Functions    │
                                    │   (one execution    │
                                    │    per call)        │
                                    └─────────────────────┘
                                               │
   1. StartTranscription ──► Amazon Transcribe (diarisation + PII redaction)
   2. Wait / CheckTranscription  (20s poll loop)
   3. PrepareTranscript ──► speaker-attributed dialogue + talk-time metrics
   4. AnalyzeCall ──────► Amazon Bedrock, ONE tool-constrained call that returns
                          summary + extracted fields + classification as JSON
   5. PersistResults ───► DynamoDB (hot: agent screen, review queue)
                       └► S3 curated/ + Glue/Athena (cold: analytics, BI)
                       └► SNS (compliance flags notify immediately)
                                               │
                                               ▼
                         API Gateway ──► Lambda ──► dashboard / agent review
```

Two consumers, two paths, deliberately separated:

| | Agent wrap-up note | Management dashboard |
|---|---|---|
| Latency need | 2–5 minutes after hang-up | hourly or daily is fine |
| Store | DynamoDB | S3 curated + Athena |
| Shape | prose a human reads | scalar columns a GROUP BY reads |
| Volume pattern | point lookups | range scans |

That split is the most important design decision in the whole system. It is why
the dashboard never gets expensive and why the agent never waits.

---

## 1. Prerequisites

On your machine:

| Tool | Why | Install |
|---|---|---|
| AWS CLI v2 | credentials, S3 uploads, smoke tests | `brew install awscli` / [docs](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html) |
| Terraform ≥ 1.5 | the whole stack | `brew install terraform` / [docs](https://developer.hashicorp.com/terraform/install) |
| Python 3.11+ | layer build, test-call generator, local prompt loop | usually present |
| jq | reading CLI output in the scripts | `brew install jq` |

In AWS:

* An account with admin (or enough to create S3, Lambda, Step Functions,
  DynamoDB, IAM roles, API Gateway, Glue, SNS, SQS, CloudWatch, Budgets).
* **Bedrock model access granted** in the region you deploy to. This is the one
  thing Terraform cannot do for you, and it fails at runtime rather than at
  deploy time, so do it first — section 3.

```bash
aws configure                 # key, secret, region us-east-1, output json
aws sts get-caller-identity   # should print your account id
```

---

## 2. Get the code

```bash
unzip callinsight.zip && cd callinsight
chmod +x scripts/*.sh
```

```
callinsight/
├── infra/              Terraform: every AWS resource
├── src/                Lambda source, one package, six handlers
│   ├── common/         taxonomy, output schema, prompts, utils  ← the contract
│   ├── start_transcription/   check_transcription/
│   ├── prepare_transcript/    analyze_call/
│   ├── persist_results/       api/
├── dashboard/index.html       zero-dependency management dashboard
├── scripts/            preflight, deploy, test calls, local prompt loop, teardown
├── athena/queries.sql  the ten questions a contact-centre director asks
└── docs/               this runbook, architecture decisions, cost model
```

---

## 3. Grant Bedrock model access (do this first)

Open the Bedrock console in your region:

```
https://us-east-1.console.aws.amazon.com/bedrock/home?region=us-east-1#/modelaccess
```

Enable at least:

* **Claude Haiku** (small, fast — the first-pass model, handles 90–95% of calls)
* **Claude Sonnet** (the escalation model for low-confidence and flagged calls)

Access is usually instant. Then confirm what your account can actually invoke:

```bash
aws bedrock list-inference-profiles --region us-east-1 \
  --query 'inferenceProfileSummaries[].inferenceProfileId' --output table
```

Use an **inference profile id** (the `us.` prefix) rather than a bare model id —
it routes across regions, which gives far better throughput headroom at the same
price. Put whatever you find into `infra/terraform.tfvars` in the next step.

> If `anthropic.claude-3-5-haiku-...` is not listed, the default in
> `variables.tf` will not work. Pick the nearest equivalent from the list and
> set it explicitly. Everything else in the stack is model-agnostic.

---

## 4. Configure

```bash
cat > infra/terraform.tfvars <<'EOF'
aws_region          = "us-east-1"
environment         = "dev"
alert_email         = "you@example.com"      # confirm the SNS email after apply
monthly_budget_usd  = 40

# from `aws bedrock list-inference-profiles`
model_id            = "us.anthropic.claude-3-5-haiku-20241022-v1:0"
escalation_model_id = "us.anthropic.claude-sonnet-4-20250514-v1:0"

transcribe_mode     = "standard"   # or "call_analytics"
audio_layout        = "channel"    # dual-channel telephony audio
reserved_concurrency = 10          # spend brake on the Bedrock Lambda
audio_retention_days = 30
EOF
```

Then run the preflight, which checks every failure mode that is checkable before
you spend anything:

```bash
./scripts/preflight.sh
```

It verifies tooling, credentials, that Transcribe and Bedrock are reachable in
your region, and — the important one — that it can actually invoke each
configured model. Fix anything it reports before continuing.

---

## 5. Deploy

```bash
./scripts/deploy.sh
```

Three to five minutes. What it does:

1. **Builds a Lambda layer** with a pinned recent boto3. The managed runtime's
   bundled boto3 lags and often predates the Bedrock Converse `toolConfig`
   parameter; pinning removes the single most common "works locally, fails in
   Lambda" failure.
2. `terraform init` and `terraform apply`.
3. Prints the outputs you need.

To see the plan without changing anything: `./scripts/deploy.sh plan`.

Afterwards:

```bash
terraform -chdir=infra output                 # everything
terraform -chdir=infra output -raw api_base_url
terraform -chdir=infra output -raw api_key    # sensitive, also in SSM
```

**Confirm the SNS subscription email** that AWS sends you, or alarms and
compliance notifications will go nowhere.

Smoke test:

```bash
URL=$(terraform -chdir=infra output -raw api_base_url)
KEY=$(terraform -chdir=infra output -raw api_key)
curl -s "$URL/health" | jq
curl -s -H "x-api-key: $KEY" "$URL/metrics" | jq '.total_calls'
```

---

## 6. Put a call through it

### 6a. Generate realistic test recordings

```bash
python3 scripts/generate_test_calls.py --count 12 --upload
```

This uses Amazon Polly to synthesise twelve scripted banking calls as
**dual-channel 8 kHz WAV files** — agent on the left channel, customer on the
right, exactly as a Genesys or Amazon Connect recorder produces — and uploads
them to `s3://<bucket>/audio/<today>/`, which triggers the pipeline.

8 kHz narrowband on purpose: generating clean studio audio would flatter the
speech recognition and hide the word error rate you will really get from a phone
line.

The twelve calls are chosen to break things, not to flatter the system:

| Call | What it tests |
|---|---|
| 0001 fee dispute, resolved | the happy path |
| 0002 unauthorised card charges | Reg E flag, dollar extraction |
| 0003 Zelle to the wrong number | angry customer, no bank liability |
| 0004 mortgage escrow shortfall | long, numbers-heavy, technical |
| 0005 formal complaint + supervisor | CFPB-reportable language |
| 0006 job loss, cannot pay | hardship + vulnerability flags |
| 0007 login/MFA failure | mundane — must *stay* mundane |
| 0008 "grandson" urgently needs $9,000 | elder exploitation detection |
| 0009 two topics in one call | secondary categories |
| 0010 wrong department, 20 seconds | the cheap path |
| 0011 near-silent call | **must not be hallucinated into a story** |
| 0012 closure over rates | retention signal |

Calls 0011 and 0008 are the two to look at first. 0011 proves the system
abstains instead of inventing; 0008 proves it catches something a rushed agent
might not.

### 6b. Watch it process

```bash
aws stepfunctions list-executions \
  --state-machine-arn $(terraform -chdir=infra output -raw state_machine_arn) \
  --max-results 20 --query 'executions[].{name:name,status:status,started:startDate}' \
  --output table
```

Or open the console link from `terraform -chdir=infra output state_machine_console_url`
and click into one execution. Each step shows its input and output, which is how
you debug a summary that looks wrong.

Expect **90 seconds to 3 minutes** end to end for a one-minute recording. A real
ten-minute call lands at roughly 2–4 minutes, inside the stated SLA.

### 6c. Read the results

```bash
# one call
aws dynamodb get-item \
  --table-name $(terraform -chdir=infra output -raw dynamodb_table) \
  --key '{"pk":{"S":"CALL#CALL-0005"},"sk":{"S":"ANALYSIS"}}' \
  | jq -r '.Item | {summary:.summary.S, category:.primary_category.S,
                    complaint:.complaint_expressed.BOOL,
                    flags:[.compliance_flags.L[].S]}'

# or through the API
curl -s -H "x-api-key: $KEY" "$URL/calls/CALL-0005" | jq '{summary, compliance_flags, action_items}'
```

---

## 7. Open the dashboard

Open `dashboard/index.html` in a browser — from disk, from a local web server,
or from anywhere you host it. On first load it asks for the API URL and key and
stores them in that browser only. Nothing is baked into the file, so the same
file can be shared without leaking a credential.

```bash
python3 -m http.server 8080 --directory dashboard
# http://localhost:8080
```

Twelve calls make a thin dashboard. To see what it looks like with real history
without transcribing anything:

```bash
python3 scripts/seed_dashboard_data.py --days 28
```

That writes a few hundred plausible records straight into DynamoDB and the
curated S3 prefix — weekday/weekend volume curves, a believable category mix,
and a deliberate billing-fee spike in the last four days so the week-over-week
panel has a story to find. Seeded rows are marked `model_id = "seeded"` and
`agent_id = SEED-*`; remove them with `--delete`.

The dashboard also runs with no AWS at all: click "Use sample data instead".

---

## 8. The loop you will actually spend time in

The pipeline proves the plumbing. The *output quality* is improved somewhere
else: locally, against text, for a tenth of a cent a shot.

```bash
python3 scripts/analyze_local.py --call CALL-0005
python3 scripts/analyze_local.py --all --csv runs/v1.csv
# edit src/common/prompts.py, bump PROMPT_VERSION
python3 scripts/analyze_local.py --all --csv runs/v2.csv
# diff the two CSVs: did categories move? did confidence drop? did the
# complaint on CALL-0005 survive?
```

Four seconds per call instead of a four-minute round trip, and no Transcribe
spend. When the output is right, `./scripts/deploy.sh` ships it.

**Where to change what:**

| Want to change | Edit |
|---|---|
| Issue categories | `src/common/taxonomy.py` |
| What the LLM must return | `src/common/schema.py` |
| How it is told to behave | `src/common/prompts.py` (bump `PROMPT_VERSION`) |
| Which model | `infra/terraform.tfvars` → `model_id` |
| Speaker handling, redaction | `src/start_transcription/handler.py` |
| Dashboard metrics | `src/api/handler.py` → `get_metrics` |

---

## 9. What this costs

### Your demo

| Item | Quantity | Cost |
|---|---|---|
| Polly (12 test calls) | ~9k characters | $0.04 |
| Transcribe standard | ~15 audio-minutes | $0.36 |
| Bedrock, small model | 12 calls × ~2.5k tokens | < $0.02 |
| Step Functions | ~100 transitions | < $0.01 |
| Lambda, DynamoDB, API | trivial | < $0.05 |
| **Total for a full demo run** | | **well under $1** |

Idle cost of leaving the stack up: roughly **$1–3 per month** (S3 storage,
DynamoDB PITR, log retention). Running 100 test calls a week for a month lands
around **$15**. Your 200 credits are in no danger — provided you do not point it
at a large real corpus by accident, which is what `reserved_concurrency` and the
budget alarm are there to prevent.

### Production at the stated volume

50,000 calls/day × 10 minutes = **500,000 audio-minutes/day ≈ 8,333 audio-hours/day**.

Token volume, which drives the Bedrock line: a 10-minute call is ~2,000
transcript tokens in and ~700 tokens of structured output. Across 50k calls that
is **~100M input and ~35M output tokens per day**.

| Component | Daily | Monthly | Basis |
|---|---|---|---|
| Transcribe standard @ $0.024/min | $12,000 | ~$360,000 | 500,000 audio-min/day |
| *or* Call Analytics @ $0.030/min | $15,000 | ~$450,000 | +25% for sentiment and talk metrics |
| Bedrock, small model only | ~$220 | ~$6,600 | 100M in @ $0.80/M, 35M out @ $4/M |
| Bedrock, two-tier (8% escalated) | ~$290 | ~$8,700 | + 8M in @ $3/M, 2.8M out @ $15/M |
| Step Functions | ~$21 | ~$640 | ~17 transitions/call @ $25/M |
| Lambda | ~$6 | ~$180 | ~10 invocations/call, ~6 GB-s/call |
| S3 | ~$8 | ~$250 | 250 GB/day audio, 30-day life, ~350k PUT/day |
| DynamoDB on-demand | ~$2 | ~$80 | ~5 KB item, base + 2 GSIs, 400-day TTL |
| **Total (standard ASR, two-tier LLM)** | **~$12,320** | **~$370,000** | |

Prices are AWS list as of this writing and move; re-check before quoting them.

Three things fall out of that table and they are the ones worth saying in a
design review:

1. **ASR is ~97% of the bill.** Every optimisation that matters is an ASR
   optimisation: self-hosting Whisper or Parakeet on batched GPUs can cut it by
   60–80% at the cost of running the infrastructure; skipping calls under 30
   seconds removes maybe 8% of volume for free; negotiated enterprise pricing is
   real at this scale.
2. **The LLM is about 2% of the bill, which is exactly why two-tier routing is
   worth it.** Better handling of the hard 8% of calls costs ~$2k/month against
   a $370k bill.
3. **Everything else together is under 0.5%.** Step Functions, Lambda, DynamoDB
   and S3 are rounding error here, so do not spend design time optimising them.
   Picking Express workflows to save $400/month while ASR runs at $360k is the
   kind of misallocation that shows up in an architecture review.

And the business case runs the other way: 50,000 calls/day × 60 seconds of
after-call work ≈ **833 agent-hours/day**. At $25/hour loaded that is **~$21,000
per day, ~$625,000 per month** of agent time this pipeline is attacking. The
system pays for itself if it removes a third of the wrap-up time.

### Capacity, if someone asks

* 8,333 audio-hours/day flat = ~347 audio-hours per wall-clock hour.
* Contact centres are not flat — assume **3–4× at peak** → ~1,000–1,400
  audio-hours/hour.
* Managed Transcribe absorbs that; the quota to raise is concurrent jobs.
* Self-hosted at ~25× realtime per GPU worker, that is **~40–55 GPU workers** at
  peak. That number is the entire build-vs-buy argument.

---

## 10. Operate it

```bash
# ops dashboard: throughput, SLA p90, per-step latency, token spend
terraform -chdir=infra output ops_dashboard_url

# what failed and why
aws logs tail /aws/lambda/callinsight-dev-analyze-call --follow --since 1h

# anything stuck in the dead letter queue means a call never got a summary
aws sqs get-queue-attributes \
  --queue-url $(aws sqs get-queue-url --queue-name callinsight-dev-event-dlq --query QueueUrl --output text) \
  --attribute-names ApproximateNumberOfMessagesVisible
```

Alarms already wired to your email:

| Alarm | Means |
|---|---|
| `pipeline-failures` | a call failed end to end; the agent has no generated note |
| `sla-p90-over-5min` | p90 processing time crossed the stated SLA |
| `event-dlq-not-empty` | an upload event never reached the pipeline — silent data loss |
| `analyze-call-errors` | Bedrock throttling, model access revoked, or a schema break |
| budget 50/80/100% | your credits |

Run the Athena queries in `athena/queries.sql` weekly. Query 7 (model quality and
spend) and query 8 (unmapped calls) are the two that keep the system honest over
time.

---

## 11. Tear it down

```bash
./scripts/teardown.sh
```

Empties the versioned bucket, deletes the Transcribe jobs Terraform does not
own, then `terraform destroy`. Confirm in Cost Explorer that nothing is left.

---

## 12. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `AccessDeniedException` from Bedrock | model access not granted in this region | Bedrock console → Model access; re-run `preflight.sh` |
| `ValidationException: ... is not supported` | wrong model id for the region | `aws bedrock list-inference-profiles` and update `model_id` |
| `Converse is not a valid operation` | stale boto3 | the layer build failed — re-run `./scripts/deploy.sh`, check the pip step |
| Execution stuck in `WaitForTranscription` | Transcribe job failed | `aws transcribe get-transcription-job --transcription-job-name <call-id>-standard` |
| `BadRequestException: invalid media format` | file extension doesn't match content | upload `.wav`/`.mp3` matching the real encoding |
| Everything labelled `SPEAKER`, one blob | mono audio with `audio_layout = "channel"` | set `audio_layout = "speaker"` or supply dual-channel audio |
| Agent and customer swapped | your recorder puts the customer on channel 0 | flip `layout_map` in `src/prepare_transcript/handler.py` |
| Pipeline never starts | EventBridge notification off, or wrong prefix | upload under `audio/`; check `aws_s3_bucket_notification` applied |
| Dashboard shows 0 calls | wrong date range, or nothing processed | widen to 30d; check Step Functions executions |
| `401 unauthorized` from the API | key mismatch | `terraform -chdir=infra output -raw api_key`, re-paste under Connection |
| Terraform: bucket already exists | S3 names are globally unique | set `data_bucket_name_override` |
| `destroy` fails on the bucket | versioned objects remain | `./scripts/teardown.sh` does this for you; re-run it |

---

## 13. What would have to change before this touched a real customer

This is a working system, not a production banking system. The honest list:

**Security and privacy**
* Customer-managed KMS key on the bucket, the table and the topics, so key
  access is an auditable, revocable control separate from IAM.
* VPC endpoints for S3, Bedrock, DynamoDB; no traffic over the public internet.
* Replace the shared-secret API key with Cognito or IAM auth. The current one is
  honest demo-grade and nothing more.
* Split the unredacted transcript (if you keep one at all) into its own bucket
  with its own, much tighter, access policy.

**Compliance**
* Retention and legal hold driven by the bank's schedule, not by
  `audio_retention_days = 30`. Calls under litigation hold must be exempt from
  lifecycle expiry — today they are not.
* Consent: two-party-consent states, the recording disclosure, and which calls
  are excluded from processing entirely.
* Model risk management (SR 11-7): the stack already records `model_id`,
  `prompt_version` and token counts on every record, which is the raw material
  for that documentation, but the validation exercise itself is work.
* CFPB complaint handling: a `cfpb_reportable_complaint` flag needs to create a
  case in the complaints system, not just send an email.

**Quality**
* A human-labelled gold set of several hundred calls, with category, resolution
  and complaint labels agreed by two reviewers. Without it nobody can say
  whether this works, and every argument about quality is an argument about
  anecdotes.
* Track word error rate by accent, dialect and language. Uneven ASR accuracy
  across a diverse customer base is a fair-treatment issue, not just a tech one.
* Use the agent's edits as the standing evaluation signal — `edited_summary` is
  stored beside the original precisely for this.

**Integration**
* Call metadata from the real CTI platform (Genesys, NICE, Five9, Amazon
  Connect) rather than S3 object metadata.
* Write the approved note back into the CRM, which is where the agent actually
  lives. Today the loop ends at the dashboard.
* Firehose in front of the curated prefix to batch many calls per file, and a
  nightly Parquet conversion. At 50k files/day the small-file overhead starts to
  dominate Athena cost.

**Scale**
* Pre-aggregated daily rollups for the dashboard instead of folding DynamoDB
  query results in the API Lambda. That approach is correct and cheap at demo
  volume and wrong at 50k/day; the swap point is in the API handler's docstring.
