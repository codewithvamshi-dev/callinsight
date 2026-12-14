"""
Step 2. Poll the Transcribe job.

The state machine loops Wait -> CheckTranscription -> Choice. Polling, not a
callback, because Transcribe's own completion events are not available in every
region and a 20 second poll on a Standard workflow costs fractions of a cent
per call. The loop is bounded by `attempt` so a stuck job fails the execution
instead of looping until the Step Functions one-year limit.
"""

import os

from common.util import client, log_event

MAX_ATTEMPTS = int(os.environ.get("MAX_POLL_ATTEMPTS", "60"))  # 60 x 20s = 20 min


def handler(event, context):
    mode = event.get("mode", "standard")
    job_name = event["job_name"]
    attempt = int(event.get("transcription", {}).get("attempt", 0)) + 1

    tx = client("transcribe")

    if mode == "call_analytics":
        job = tx.get_call_analytics_job(CallAnalyticsJobName=job_name)["CallAnalyticsJob"]
        status = job["CallAnalyticsJobStatus"]
        transcript_uri = (job.get("Transcript") or {}).get("RedactedTranscriptFileUri") or (
            job.get("Transcript") or {}
        ).get("TranscriptFileUri")
    else:
        job = tx.get_transcription_job(TranscriptionJobName=job_name)["TranscriptionJob"]
        status = job["TranscriptionJobStatus"]
        transcript_uri = (job.get("Transcript") or {}).get("RedactedTranscriptFileUri") or (
            job.get("Transcript") or {}
        ).get("TranscriptFileUri")

    failure = job.get("FailureReason")

    if attempt >= MAX_ATTEMPTS and status not in ("COMPLETED", "FAILED"):
        status = "FAILED"
        failure = f"transcription did not complete within {MAX_ATTEMPTS} polls"

    log_event(
        "transcription_poll",
        call_id=event.get("call_id"),
        job_name=job_name,
        status=status,
        attempt=attempt,
    )

    out = dict(event)
    out["transcription"] = {
        "status": status,
        "attempt": attempt,
        "transcript_uri": transcript_uri,
        "failure_reason": failure,
        "started_at": str(job.get("CreationTime") or ""),
        "completed_at": str(job.get("CompletionTime") or ""),
    }
    return out
