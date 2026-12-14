# CallInsight

Post-call AI for a bank contact centre, as a deployable reference implementation.

A call recording lands in S3. About three minutes later there is an agent wrap-up
note and a structured record: issue category, resolution status, sentiment,
extracted amounts and reference numbers, and any regulatory trigger the call
raised. Transcription, summarisation, key-information extraction, issue
classification and compliance flagging, in one event-driven pipeline you can
read, run and change.

```
S3 audio/ → EventBridge → Step Functions
   → Amazon Transcribe (dual-channel diarisation + PII redaction at source)
   → Amazon Bedrock (one schema-constrained call: summary + extraction + classification)
   → DynamoDB (agent note, review queue)  +  S3/Athena (analytics)
   → API Gateway → dashboard
```

Everything here is Terraform, Python and one HTML file. No vendor, no SaaS
account, no managed product to configure.

## The finding worth reading even if you never run this

At 50,000 calls a day and ten minutes a call, this pipeline costs roughly
$370,000 a month. **Speech recognition is about 97% of that. The LLM is about
2%.** Step Functions, Lambda, DynamoDB and S3 together are under 0.5%.

| Component | Monthly | Basis |
|---|---|---|
| Transcribe standard @ $0.024/min | ~$360,000 | 500,000 audio-min/day |
| Bedrock, two-tier routing | ~$8,700 | 100M input / 35M output tokens per day |
| Step Functions | ~$640 | ~17 transitions per call |
| Lambda | ~$180 | ~10 invocations per call |
| S3 | ~$250 | 250 GB/day, 30-day retention |
| DynamoDB on-demand | ~$80 | ~5 KB item, base table + 2 GSIs |

Nearly every architecture discussion of LLM call summarisation optimises the 2%.
Picking Express workflows to save $400 a month while ASR runs at $360,000 is the
kind of misallocation that shows up in a design review. The whole model, with the
arithmetic, is in [docs/RUNBOOK.md](docs/RUNBOOK.md#9-what-this-costs).

## Quick start

```bash
# Grant Bedrock model access in the console first (RUNBOOK §3), then:
./scripts/preflight.sh      # checks credentials, region, and real model access
./scripts/deploy.sh         # ~4 minutes

# Push real-sounding calls through it. Amazon Polly synthesises twelve scripted
# banking calls as dual-channel 8 kHz WAV, the way a telephony recorder makes them.
python3 scripts/generate_test_calls.py --count 12 --upload

# Give the dashboard some history without transcribing anything
python3 scripts/seed_dashboard_data.py --days 28

# Open dashboard/index.html and paste in:
terraform -chdir=infra output -raw api_base_url
terraform -chdir=infra output -raw api_key

./scripts/teardown.sh       # when you are done
```

The handlers run offline with no AWS account, no credentials and no network:

```bash
python3 -m pytest tests/ -q
```

A full demo run costs **under $1**. An idle stack is about **$1–3 a month**.

## What makes this different from a transcript-summarising demo

Six decisions, each of which is the difference between a demo and something a
bank would let near a customer record.

**Classification is a closed enum, enforced by the output schema.** Fourteen
categories, eighty-two sub-categories, in
[`src/common/taxonomy.py`](src/common/taxonomy.py). Free-text categories
fragment into "billing issue", "billing problem" and "fee dispute" for the same
call, and the dashboard that justified the project then shows four thin bars
where one tall one belongs. The model physically cannot return a label outside
the list.

**One Bedrock call, not three.** Summary, extraction and classification come
from a single tool-constrained
[Converse](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_Converse.html)
call with `toolChoice` forcing the schema. Three passes would be three times the
input tokens on the same transcript and three chances for the outputs to
disagree about what the call was about.

**Abstention is designed in.** A silent, partial or wrong-number recording comes
back described as one. A transcript under fifteen words never reaches the model
at all. One of the twelve test calls exists only to check that the system
refuses to invent a story.

**Regulatory triggers are flagged with a deliberate bias toward false
positives.** Reg E unauthorised EFT claims, Reg Z billing errors, FCRA credit
report disputes, CFPB-reportable complaints, hardship requests, suspected
exploitation of an elderly caller. A human clears a false positive in seconds;
nobody catches a false negative. Any flag forces human review in code, whatever
confidence the model reported.

**PII is handled at transcription time.** Transcribe content redaction runs with
`RedactionOutput = "redacted"`, so the unredacted transcript is never written
anywhere. There is no bucket to secure and no object to leak. A regex pass
catches what redaction misses, including on non-English calls where managed
redaction does not apply at all.

**Every record carries its provenance.** Model id, prompt version, token counts
and latency. A regulated deployment goes through model risk management, and
"which prompt produced this note in March" has to be a column.

## What is in here

```
infra/          Terraform: S3, EventBridge, Step Functions, Lambda, DynamoDB,
                Glue/Athena, API Gateway, IAM, alarms, budget guard
src/
  common/       taxonomy · output schema · prompts   ← the contract everything shares
  start_transcription/  check_transcription/
  prepare_transcript/   analyze_call/
  persist_results/      api/
dashboard/      management dashboard, no dependencies, runs on sample data offline
scripts/        preflight · deploy · synthetic call generator · local prompt loop · teardown
athena/         ten queries a contact-centre director actually asks
tests/          12 offline tests, no AWS required
docs/           runbook and architecture decisions
```

| | |
|---|---|
| **[docs/RUNBOOK.md](docs/RUNBOOK.md)** | A to Z: prerequisites, deploy, test, operate, cost, troubleshoot, tear down |
| **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** | Every design decision, the alternative rejected, and the condition under which it flips |

## Iterating on output quality

The pipeline proves the plumbing. Output quality improves somewhere else:
locally, against text, in four seconds and a fraction of a cent per call.

```bash
python3 scripts/analyze_local.py --call CALL-0005
python3 scripts/analyze_local.py --all --csv runs/v1.csv
# edit src/common/prompts.py, bump PROMPT_VERSION
python3 scripts/analyze_local.py --all --csv runs/v2.csv
# diff the CSVs: did categories move? did confidence drop? did the complaint survive?
```

| Want to change | Edit |
|---|---|
| Issue categories | `src/common/taxonomy.py` |
| What the model must return | `src/common/schema.py` |
| How it is told to behave | `src/common/prompts.py` (bump `PROMPT_VERSION`) |
| Model, region, retention, budget | `infra/terraform.tfvars` |
| Dashboard metrics | `src/api/handler.py` → `get_metrics` |

## Status and honest limits

This is a working reference implementation, not a production banking system. It
has no accuracy numbers, because there is no human-labelled gold set yet, and an
invented F1 would be worse than none.
[docs/RUNBOOK.md §13](docs/RUNBOOK.md#13-what-would-have-to-change-before-this-touched-a-real-customer)
is the full list of what would have to change first. The short version:
customer-managed KMS keys, VPC endpoints, real auth in place of the shared
secret, retention driven by a legal schedule with litigation hold, model risk
management documentation, word error rate measured by accent and language, and
write-back into the CRM where the agent actually works.

Issues and pull requests welcome, particularly from anyone who has run post-call
AI at volume and thinks the cost model above is wrong.

## Licence

MIT. See [LICENSE](LICENSE).
