"""
Step 1 of the pipeline. Start an Amazon Transcribe job for one call recording.

Why a Lambda and not a Step Functions SDK integration: job names have to be
sanitised, the job type depends on configuration, redaction settings depend on
language, and an already-running job for the same call has to be treated as
success rather than an error. That logic belongs in code, not in a state
machine definition.

TRANSCRIBE_MODE picks between the two products:

  standard        start_transcription_job      ~$0.024/audio-minute
                  Speech to text plus diarisation and PII redaction. Everything
                  this system actually needs.

  call_analytics  start_call_analytics_job     ~$0.03/audio-minute
                  Adds turn-level sentiment, talk/silence/interruption metrics,
                  non-talk time and issue/outcome detection computed by AWS.
                  Worth the extra 25% in production because the talk-time and
                  interruption metrics feed agent coaching without any LLM
                  cost, and because its redaction covers the audio as well as
                  the transcript.

Both paths produce a transcript this pipeline can parse; prepare_transcript
handles either shape.
"""

import os

from common.util import (
    call_id_from_key,
    client,
    log_event,
    media_format_from_key,
    sanitize_job_name,
)

DATA_BUCKET = os.environ["DATA_BUCKET"]
MODE = os.environ.get("TRANSCRIBE_MODE", "standard")
LANGUAGE = os.environ.get("LANGUAGE_CODE", "en-US")
# "channel"  -> telephony stereo, agent on one leg and customer on the other.
#               Free, exact speaker separation. Always prefer this.
# "speaker"  -> mono recording, Transcribe guesses who is who. Works, but
#               mislabels on crosstalk, which then poisons the summary.
AUDIO_LAYOUT = os.environ.get("AUDIO_LAYOUT", "channel")
VOCABULARY_NAME = os.environ.get("VOCABULARY_NAME", "")
DATA_ACCESS_ROLE_ARN = os.environ.get("TRANSCRIBE_DATA_ACCESS_ROLE_ARN", "")


def _redaction_settings():
    """
    PII redaction happens here, at the earliest possible point, so that no
    unredacted text ever reaches the LLM. RedactionOutput='redacted' means
    Transcribe writes only the redacted transcript; it never persists the raw
    one. That is the setting a bank's privacy review will ask about.

    Switch to 'redacted_and_unredacted' only if you have a legitimate need for
    the raw transcript and a separate, tighter-access bucket to put it in.

    Content redaction is en-US only. Other languages fall through unredacted,
    so prepare_transcript applies a regex safety net as well.
    """
    if LANGUAGE != "en-US":
        return None
    return {
        "RedactionType": "PII",
        "RedactionOutput": os.environ.get("REDACTION_OUTPUT", "redacted"),
        "PiiEntityTypes": [
            "BANK_ACCOUNT_NUMBER",
            "BANK_ROUTING",
            "CREDIT_DEBIT_NUMBER",
            "CREDIT_DEBIT_CVV",
            "CREDIT_DEBIT_EXPIRY",
            "PIN",
            "EMAIL",
            "ADDRESS",
            "NAME",
            "PHONE",
            "SSN",
        ],
    }


def handler(event, context):
    """
    event comes from the EventBridge rule, reshaped by the state machine:
      { "bucket": "...", "key": "audio/...", "size": 123, "received_at": "..." }
    """
    bucket = event["bucket"]
    key = event["key"]

    call_id = call_id_from_key(key)
    job_name = sanitize_job_name(f"{call_id}-{MODE}")
    media_uri = f"s3://{bucket}/{key}"
    media_format = media_format_from_key(key)

    tx = client("transcribe")
    redaction = _redaction_settings()

    try:
        if MODE == "call_analytics":
            if not DATA_ACCESS_ROLE_ARN:
                raise RuntimeError(
                    "call_analytics mode requires TRANSCRIBE_DATA_ACCESS_ROLE_ARN"
                )
            params = {
                "CallAnalyticsJobName": job_name,
                "Media": {"MediaFileUri": media_uri},
                "OutputLocation": f"s3://{DATA_BUCKET}/transcripts/{call_id}/analytics.json",
                "DataAccessRoleArn": DATA_ACCESS_ROLE_ARN,
                # Call analytics requires the two speakers to be assigned to
                # channels. With a mono file you must pre-split the audio.
                "ChannelDefinitions": [
                    {"ChannelId": 0, "ParticipantRole": "AGENT"},
                    {"ChannelId": 1, "ParticipantRole": "CUSTOMER"},
                ],
                "Settings": {},
            }
            if redaction:
                params["Settings"]["ContentRedaction"] = redaction
            if VOCABULARY_NAME:
                params["Settings"]["VocabularyName"] = VOCABULARY_NAME
            tx.start_call_analytics_job(**params)
        else:
            settings = {}
            if AUDIO_LAYOUT == "channel":
                settings["ChannelIdentification"] = True
            else:
                settings["ShowSpeakerLabels"] = True
                settings["MaxSpeakerLabels"] = 2
            if VOCABULARY_NAME:
                settings["VocabularyName"] = VOCABULARY_NAME

            params = {
                "TranscriptionJobName": job_name,
                "LanguageCode": LANGUAGE,
                "Media": {"MediaFileUri": media_uri},
                "MediaFormat": media_format,
                "OutputBucketName": DATA_BUCKET,
                "OutputKey": f"transcripts/{call_id}/transcript.json",
                "Settings": settings,
            }
            if redaction:
                params["ContentRedaction"] = redaction
            tx.start_transcription_job(**params)

        log_event("transcription_started", call_id=call_id, job_name=job_name, mode=MODE)

    except tx.exceptions.ConflictException:
        # Same object delivered twice, or a retry after a partial failure.
        # The job already exists, which is exactly the state we want, so this
        # is success. This is what makes the pipeline idempotent.
        log_event("transcription_job_exists", call_id=call_id, job_name=job_name)

    return {
        "call_id": call_id,
        "job_name": job_name,
        "mode": MODE,
        "bucket": bucket,
        "key": key,
        "media_uri": media_uri,
        "language_code": LANGUAGE,
        "channel_layout": AUDIO_LAYOUT,
        "transcription": {"status": "IN_PROGRESS"},
    }
