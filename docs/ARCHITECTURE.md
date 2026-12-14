# Design decisions and the trade-offs behind them

This document exists because the brief was explicit: *"there is no right or
wrong answer, there are trade-offs"* and *"if you use a particular tool, we want
to know why you're using that."* Every section below is a decision, the
alternative that was rejected, and the condition under which the decision flips.

The stated scale throughout: **50,000 calls/day, 10 minutes average, summary
available 2–5 minutes after the call ends.**

---

## 1. Ingestion — how the recording gets into the pipeline

**Decision: S3 → EventBridge → Step Functions.**

Rejected:

| Alternative | Why not |
|---|---|
| Poll the bucket on a schedule | At 50k/day the list operations alone are wasteful, and the 2–5 minute SLA becomes "up to one poll interval plus processing". Event-driven is both cheaper and faster. |
| S3 → Lambda notification directly | Works, but one bucket notification supports a limited set of consumers, cannot filter richly, and has no archive or replay. EventBridge gives filtering, multiple independent consumers (analytics, QA sampling, archival) and a DLQ without touching the bucket again. |
| SQS between S3 and the workers | Good for smoothing a burst into a fixed worker pool. Unnecessary here because Step Functions + Lambda already scale elastically, and it adds a hop. Add it when you move ASR in-house and have a fixed GPU pool to feed. |

**Idempotency**, which matters more than the transport choice: S3 can deliver an
event more than once, and a retry can re-run a step. The call id is derived
deterministically from the object key, so the same recording always produces the
same `call_id`, the same Transcribe job name (a duplicate start returns
`ConflictException`, which is treated as success) and the same DynamoDB item
(overwritten, not duplicated). Reprocessing a call is safe, which is what makes
a prompt change rolled out over yesterday's calls a non-event.

**Metadata.** The pipeline needs more than audio: call id, agent id, queue/line
of business, start time, customer id. Here that rides as S3 object metadata; in
production it comes from the contact-centre platform. Without it the dashboard
cannot slice by agent or by line of business, which is most of the value. *This
is one of the first questions to ask in a real design session.*

---

## 2. Speech to text

**Decision: Amazon Transcribe, standard job, with content redaction and
channel-based diarisation. Call Analytics available behind one variable.**

| Option | $/audio-min | Gets you | Costs you |
|---|---|---|---|
| Transcribe standard | ~0.024 | ASR, diarisation, PII redaction, custom vocabulary | nothing to run |
| Transcribe Call Analytics | ~0.030 | + turn sentiment, talk time, interruptions, non-talk time, audio redaction | +25%, requires dual-channel |
| Self-hosted Whisper large-v3 | ~0.002–0.008 effective | best-in-class WER, full control, no data leaves your VPC | GPU fleet, autoscaling, batching, on-call |
| Third-party API (Deepgram, AssemblyAI) | ~0.004–0.012 | often faster and cheaper than AWS | a second vendor in the data path, a new privacy review |

At 8,333 audio-hours/day, ASR is ~97% of the system's cost, so this is *the*
economic decision. The build-vs-buy line sits around **the point where you have
a platform team**: managed is right for the first year; self-hosted is right
once ASR spend is large enough to fund two engineers and the WER gap is
understood. Call Analytics earns its 25% because it computes talk-time and
interruption metrics that would otherwise cost LLM tokens to infer, and infer
worse.

**Dual-channel is the detail that matters most and gets asked about least.**
Telephony recorders capture the agent leg and the customer leg separately. If
you get that stereo file, speaker separation is exact and free — channel 0 is
the agent, by definition. If you only get a mono mixdown, Transcribe has to
*guess* who is speaking, and it mislabels on crosstalk, which then poisons the
summary and every downstream field. **"Are the recordings mono or dual-channel?"
is the single highest-value question to ask about this system.**

Other ASR realities this design accounts for:

* **Telephony audio is 8 kHz narrowband**, often lossy-compressed. WER will be
  meaningfully worse than clean audio, and no prompt fixes that.
* **Domain vocabulary** — "Zelle", "ACH", "APR", "HELOC", "escrow", product
  names — needs a custom vocabulary, or ASR mangles exactly the words the
  classification depends on. `custom_vocabulary_name` is wired in.
* **Language mix.** Spanish is real volume at a US retail bank. Transcribe's
  content redaction is **en-US only**, which is why `prepare_transcript` also
  applies a regex redaction pass — defence in depth, and the only protection on
  non-English calls.

---

## 3. PII redaction — where, and why there

**Decision: redact at transcription time, with `RedactionOutput = "redacted"`,
plus a regex safety net before any text reaches the LLM.**

Call audio contains SSNs, card numbers, CVVs, dates of birth, addresses. The
important property is not that redaction happens but *where*: with
`RedactionOutput = "redacted"`, Transcribe never persists the unredacted
transcript at all. There is no bucket to secure, no object to leak, no "we also
keep the raw one for debugging" that turns into an incident two years later.

Where this is weaker than production-grade:

* `redacted_and_unredacted` is available and sometimes genuinely needed (a fraud
  investigation may need the digits). The right answer is a separate bucket with
  its own KMS key and a much tighter policy — not a variable flip.
* Redaction is not perfect. A customer reading a card number with pauses can
  defeat it, which is why the regex net exists.
* The audio itself is still unredacted. Call Analytics can redact the audio too;
  standard jobs cannot.

---

## 4. The LLM step — one call, tool-constrained

**Decision: a single Bedrock Converse call per transcript, with a forced tool
call whose JSON schema produces the summary, the extracted fields and the
classification together. Temperature 0. Model id pinned and recorded.**

### Why one call rather than three

The textbook design runs a summariser, then an extractor, then a classifier.
That is three times the input tokens for the same transcript and three chances
for the three outputs to disagree about what the call was about. One reading
produces one consistent set of outputs. At 50k calls/day the pipeline sends
~100M input tokens; three passes would send ~300M, turning a ~$6.6k monthly
inference bill into roughly ~$15k.

When it flips: if one task needs a much bigger model than the others, or if
latency on the summary alone becomes critical, split them. Neither applies here.

### Why tool use rather than "respond in JSON"

Asking for JSON in a prompt fails a few times per thousand — a markdown fence, a
trailing comma, a chatty preamble — and each failure is a lost call or a retry.
Bedrock's `toolConfig` with `toolChoice` forces the model to emit arguments
matching the schema. There is no parsing to fail and, crucially, **no category
outside the taxonomy is representable**. The retry logic that remains is for
throttling, not for malformed output.

### Why temperature 0 and a pinned model

The same transcript produces the same note. A bank's model risk management
function needs reproducibility and an auditable model version; `model_id`,
`prompt_version` and token counts are written onto every record for exactly
that. "Which prompt produced this note in March" is a column, not an
investigation.

### Context window: there is no chunking here, deliberately

A 10-minute call is ~1,500–2,000 transcript tokens. It fits in any modern
context window many times over. Chunk-and-reduce is a real technique for 90
minute depositions; applying it to a 10 minute support call adds latency, cost
and a summarisation-of-summaries quality loss for no benefit. The code caps at
120k characters only to stop a pathological recording from blowing up the
request.

### Two-tier model routing — where the unit economics live

The first pass runs a small, fast model. A second pass on a stronger model runs
**only** when the first returns confidence below the floor, raises a compliance
flag, or fails post-hoc validation — roughly 5–10% of traffic.

The LLM is ~2% of total system cost, and the hard 8% of calls are where the
expensive mistakes are. Escalating that 8% adds ~$2k/month against a ~$370k bill
and improves exactly the cases that matter. That asymmetry is the argument.

### Hallucination control, concretely

The prompt is explicit about three things, in this order of importance:

1. **Never invent an account number, balance, date, amount, fee, rate or
   timeframe.** If the agent said "a few days", the note says "a few days".
2. **Abstention is a correct answer.** Empty arrays, empty strings and a lower
   confidence beat a plausible guess. A note a human has to correct costs less
   than a note a human trusts and should not have.
3. **A silent or partial recording is described as such**, never reconstructed
   into a plausible call. Test call 0011 exists to check this, and that path
   skips the LLM entirely — a transcript under 15 words never reaches Bedrock.

Post-hoc validation then catches what a schema cannot express: a sub-category
that does not belong to its category, a complaint flagged without a supporting
quote, a summary too short to be real. None of these reject the record — they
annotate it and route it to human review. Silently dropping a call is worse than
flagging an imperfect one.

---

## 5. Classification — the taxonomy is the product

**Decision: a closed, two-level, multi-label taxonomy in code, enforced by the
output schema.**

This is the decision most likely to be underestimated. Left to free text, a
model emits "billing issue", "billing problem", "charge question" and "fee
dispute" for the same call. The dashboard then shows four thin bars instead of
one tall one, and the trend data — the entire reason management asked for this —
is worthless.

So: 14 primary categories, ~70 sub-categories, both enums in the schema. Plus:

* **Multi-label.** Real calls cover two topics; `secondary_categories` exists
  and test call 0009 checks it.
* **A deliberate escape hatch.** `other` / `other_unmapped` is a legitimate
  answer. Forcing a bad fit is worse than admitting none exists.
* **An evolution process.** Athena query 8 pulls everything in the unmapped
  bucket; cluster it monthly and promote recurring clusters to real categories.
  A taxonomy that never changes is a taxonomy nobody is using.

In a real engagement this would start from the bank's **existing disposition
codes**, which absolutely exist. Inventing a parallel taxonomy that does not
reconcile with the CRM's would be a serious mistake, and *"does a taxonomy
already exist?"* is the first question to ask.

Classification approach, with alternatives:

| Approach | When it wins |
|---|---|
| Zero-shot LLM with a closed enum (chosen) | day one, no labelled data, taxonomy changes are a code edit |
| Few-shot with examples per category | accuracy on genuinely ambiguous categories, at a token cost |
| Fine-tuned small classifier | once you have 10k+ labelled calls; far cheaper per call at volume |
| Embeddings + kNN | good for discovering taxonomy drift; weak as the primary classifier |

The honest path is to start zero-shot, use the agent-edit signal and a gold set
to measure, and distil to a small fine-tuned classifier once volume justifies
it. The structured output already captures everything needed to train one.

---

## 6. Orchestration

**Decision: Step Functions Standard workflow, five Lambdas.**

Rejected:

* **One long Lambda.** Transcribe is asynchronous and takes minutes. A Lambda
  that waits is a Lambda you pay for while it sleeps, and it dies at 15 minutes.
* **Express workflows.** Cheaper, but capped at 5 minutes — which the
  transcription wait can exceed on a long call. Standard costs ~$0.025 per 1,000
  transitions: 8 transitions × 50k calls/day ≈ $10/day. Worth it.
* **Airflow / MWAA.** Built for scheduled batch DAGs, not for 50,000 independent
  event-driven executions a day. Wrong shape and far more expensive.

What Step Functions buys beyond "it runs the steps": each step retries
independently with its own backoff, so a Bedrock throttle does not re-run the
expensive transcription; and **every execution is a visual, inspectable record
of what happened to one specific call** — which is the first thing anyone wants
when a summary looks wrong.

The Transcribe wait is a 20-second poll loop rather than a callback, because
completion events are not uniformly available and polling at this cost is
negligible. The loop is bounded (60 attempts ≈ 20 minutes) so a stuck job fails
the execution rather than hanging.

---

## 7. Storage — hot and cold, on purpose

| | DynamoDB | S3 curated + Glue/Athena |
|---|---|---|
| Serves | agent screen, review queue | dashboards, BI, ad-hoc analysis |
| Access | point lookup by call id; query by day; query by review state | range scans, GROUP BY, window functions |
| Latency | single-digit ms | seconds |
| Cost shape | per request | per byte scanned |

Three access patterns, three keys: `CALL#<id>` for one call, a date GSI for a
day, a review GSI for the queue. On-demand billing because contact-centre volume
is spiky by the hour.

The curated path uses **partition projection** on `dt`, which means no Glue
crawler, no crawler cost, no `ALTER TABLE ADD PARTITION` after every midnight,
and a 7-day query that reads 7 prefixes rather than listing the bucket. It is
the highest-leverage Athena setting most teams never turn on.

The demo's dashboard API folds DynamoDB query results in memory. That is correct
and cheap up to a few thousand calls a day and **wrong at 50k/day** — at that
point the dashboard reads pre-aggregated rollups or Athena, and the API only
serves single-call lookups. The swap point is documented in the handler itself
rather than left as a surprise.

Also at 50k/day: put Firehose in front of the curated prefix so many calls batch
into one file, and convert to Parquet nightly. 50,000 small JSON files per day is
the classic way to make Athena slow and expensive.

---

## 8. Human in the loop

The agent reviews the generated note before it becomes part of the customer
record. That is not a nicety — an unreviewed, model-generated note in a banking
system of record is a compliance problem waiting for an examiner.

Design detail that matters: **the edit is stored beside the original, never over
it.** `summary` keeps what the model produced; `edited_summary`, `edited_by` and
`edited_at` record what the human decided. The delta between the two is:

* the only honest measure of whether the system is any good,
* free evaluation data for the next prompt version,
* and, eventually, training data for a fine-tune.

Calls route to the queue when confidence is below the floor, when any compliance
flag is set (regardless of confidence), or when post-hoc validation finds a
problem. Everything else is auto-accepted.

---

## 9. Compliance — what makes this a bank project

The flags are not decoration; each has a consequence:

| Flag | Consequence |
|---|---|
| `reg_e_unauthorized_eft_claim` | 10 business days to investigate, provisional credit |
| `reg_z_billing_error_notice` | credit-card billing error resolution procedure |
| `fcra_credit_report_dispute` | 30-day investigation clock |
| `cfpb_reportable_complaint` | complaint register, acknowledgement and response deadlines |
| `hardship_or_loss_mitigation_request` | loss-mitigation handling obligations |
| `elder_financial_exploitation_suspected` | escalation, potentially a SAR |
| `udaap_risk_language` | the agent may have mis-stated a term — QA review |

Three design consequences:

1. **Bias towards flagging.** A human clears a false positive in seconds;
   nobody catches a false negative. The prompt says so explicitly.
2. **Flags notify, they do not merely accumulate.** A regulatory clock does not
   wait for someone to open a dashboard, so flagged calls publish to SNS
   immediately. In production that creates a case in the complaints system.
3. **Flag ⇒ human review**, enforced in code after the model responds, whatever
   confidence the model claimed.

Everything else a bank's review will raise — model risk management, retention
and legal hold, consent and two-party-consent states, residency, fair-treatment
testing of ASR accuracy across accents — is listed in `RUNBOOK.md` §13 rather
than quietly omitted.

---

## 10. Open questions a real engagement would start with

Asking these is part of the job, not a preliminary to it. In rough order of how
much the answer changes the design:

**Scoping**
1. Does an issue taxonomy already exist (disposition codes in the CRM)? How many
   categories, and does anyone trust them today?
2. Is this *replacing* the agent's note, or drafting it for approval? Different
   quality bar, different failure cost, different change-management problem.
3. Are recordings dual-channel or mono? — see §2.
4. Which contact-centre platform? It decides both ingestion and write-back.
5. What metadata arrives with the audio?

**Requirements**
6. Is 2–5 minutes a hard SLA for all 50k calls, or just for the agent-facing
   note? Can the dashboard lag an hour? (The answer is almost always yes, and it
   simplifies everything.)
7. English only, or what Spanish volume?
8. Is redaction already happening upstream in the recording platform, or is it
   ours to build?
9. Who reads the dashboard, and what decision do they make with it? That decides
   which metrics exist.
10. Cost-per-call target, or a budget envelope?

**Evidence**
11. Is there a labelled set of calls with agreed summaries and categories? If
    not, building one is the first sprint, not an afterthought.
12. Greenfield, or augmenting something that already does part of this?

---

## 11. Mapping back to the original brief

| The question asked | Where it is answered |
|---|---|
| "How would you ingest the recording from cloud storage?" | §1; `infra/pipeline.tf` |
| "How would you convert speech to text?" | §2; `src/start_transcription/` |
| "How would you use an LLM to generate the summary?" | §4; `src/analyze_call/`, `src/common/prompts.py` |
| "How would you extract key information?" | §4; `src/common/schema.py` |
| "How would you classify customer issues?" | §5; `src/common/taxonomy.py` |
| "Give us data to populate the dashboard" | §7; `src/persist_results/`, `athena/queries.sql`, `dashboard/` |
| "2–5 minutes after the call ends" | §6; the `sla-p90-over-5min` alarm |
| "50,000 calls/day, 10 minutes average" | `RUNBOOK.md` §9 |
| "There are trade-offs — tell us why this tool" | every section above |
