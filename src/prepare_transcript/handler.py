"""
Step 3. Turn the Transcribe output into a clean, speaker-attributed dialogue.

This is the least glamorous and most important Lambda in the pipeline. Transcribe
hands back a word-level JSON blob; feeding that to an LLM wastes tokens and
confuses it. What the model needs is:

    AGENT:    Thank you for calling, my name is [PII], how can I help?
    CUSTOMER: I got hit with a thirty-six dollar fee I didn't expect.

Two output shapes are handled, because start_transcription can run either
Transcribe product:
  * standard with ChannelIdentification -> results.channel_labels
  * standard with ShowSpeakerLabels     -> results.speaker_labels
  * call analytics                      -> top-level "Transcript" turn list

Also computed here:
  * duration, talk-time per speaker and silence ratio, straight from word
    timestamps. These are dashboard metrics that cost nothing because the data
    is already in hand - no LLM call needed.
  * a redaction safety net. Transcribe's content redaction is en-US only and
    does not catch every long digit string, so a regex pass masks anything
    that looks like a card or account number before the text leaves this
    function. Defence in depth: the LLM must never see a PAN.
"""

import os
import re

from common.util import call_id_from_key, client, get_json, log_event, put_json

DATA_BUCKET = os.environ["DATA_BUCKET"]
MAX_TRANSCRIPT_CHARS = int(os.environ.get("MAX_TRANSCRIPT_CHARS", "120000"))

# A 10 minute call is roughly 1,500-2,000 tokens. It fits in any modern context
# window many times over, so this pipeline does no chunking at all. The cap
# below exists only to stop a pathological 4 hour recording from blowing the
# request up; genuinely long calls are summarised in two passes by
# analyze_call's map-reduce fallback.

_PAN = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_LONG_DIGITS = re.compile(r"\b\d{7,}\b")
_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")


def scrub(text: str) -> str:
    text = _SSN.sub("[PII]", text)
    text = _PAN.sub("[PII]", text)
    text = _LONG_DIGITS.sub("[PII]", text)
    return text


def _s3_from_uri(uri: str):
    """Transcript URIs come back as https://s3.<region>.amazonaws.com/<bucket>/<key>."""
    m = re.match(r"https?://[^/]+/([^/]+)/(.+)$", uri)
    if m:
        return m.group(1), m.group(2)
    m = re.match(r"s3://([^/]+)/(.+)$", uri)
    if m:
        return m.group(1), m.group(2)
    raise ValueError(f"cannot parse transcript uri: {uri}")


def _merge(turns):
    """Collapse consecutive turns by the same speaker into one block."""
    merged = []
    for spk, text, start, end in turns:
        text = text.strip()
        if not text:
            continue
        if merged and merged[-1][0] == spk:
            prev = merged[-1]
            merged[-1] = (spk, (prev[1] + " " + text).strip(), prev[2], end)
        else:
            merged.append((spk, text, start, end))
    return merged


def _from_channel_labels(results, layout_map):
    """
    ChannelIdentification. Each channel has its own item list with timestamps;
    interleave by start time to recover the real conversation order.
    """
    items = []
    for ch in results.get("channel_labels", {}).get("channels", []):
        label = layout_map.get(str(ch["channel_label"]).replace("ch_", ""), None) or layout_map.get(
            ch["channel_label"], "SPEAKER"
        )
        for it in ch.get("items", []):
            if it.get("type") != "pronunciation" and not it.get("alternatives"):
                continue
            items.append(
                (
                    float(it.get("start_time", 0) or 0),
                    float(it.get("end_time", 0) or 0),
                    label,
                    it["alternatives"][0]["content"],
                    it.get("type", "pronunciation"),
                )
            )
    items.sort(key=lambda x: x[0])

    turns, cur = [], None
    for start, end, label, word, typ in items:
        if cur is None or cur[0] != label:
            if cur:
                turns.append(tuple(cur))
            cur = [label, word, start, end]
        else:
            joiner = "" if typ == "punctuation" else " "
            cur[1] = cur[1] + joiner + word
            cur[3] = end
    if cur:
        turns.append(tuple(cur))
    return [(t[0], t[1], t[2], t[3]) for t in turns]


def _from_speaker_labels(results, layout_map):
    """ShowSpeakerLabels. Segments already carry a speaker label and a time range."""
    segs = results.get("speaker_labels", {}).get("segments", [])
    items = {
        (it.get("start_time"), it.get("end_time")): it["alternatives"][0]["content"]
        for it in results.get("items", [])
        if it.get("start_time")
    }
    turns = []
    for seg in segs:
        label = layout_map.get(seg["speaker_label"], seg["speaker_label"])
        words = [
            items.get((it.get("start_time"), it.get("end_time")), "")
            for it in seg.get("items", [])
        ]
        turns.append(
            (
                label,
                " ".join(w for w in words if w),
                float(seg.get("start_time", 0) or 0),
                float(seg.get("end_time", 0) or 0),
            )
        )
    return turns


def _from_call_analytics(doc):
    turns = []
    for t in doc.get("Transcript", []):
        role = t.get("ParticipantRole", "SPEAKER")
        content = t.get("Content", "")
        turns.append(
            (
                role,
                content,
                float(t.get("BeginOffsetMillis", 0)) / 1000.0,
                float(t.get("EndOffsetMillis", 0)) / 1000.0,
            )
        )
    return turns


def handler(event, context):
    call_id = event.get("call_id") or call_id_from_key(event["key"])
    uri = event["transcription"]["transcript_uri"]
    bucket, key = _s3_from_uri(uri)
    doc = get_json(bucket, key)

    # Channel 0 is the agent leg by convention; see docs/RUNBOOK.md. If your
    # recording platform puts the customer on channel 0, flip this map.
    layout_map = {
        "0": "AGENT",
        "1": "CUSTOMER",
        "ch_0": "AGENT",
        "ch_1": "CUSTOMER",
        "spk_0": "AGENT",
        "spk_1": "CUSTOMER",
        "AGENT": "AGENT",
        "CUSTOMER": "CUSTOMER",
    }

    if "Transcript" in doc and "JobName" not in doc:
        turns = _from_call_analytics(doc)
        analytics = {
            "aws_sentiment": doc.get("ConversationCharacteristics", {}).get("Sentiment"),
            "talk_time": doc.get("ConversationCharacteristics", {}).get("TalkTime"),
            "interruptions": doc.get("ConversationCharacteristics", {}).get("Interruptions"),
            "non_talk_time": doc.get("ConversationCharacteristics", {}).get("NonTalkTime"),
        }
    else:
        results = doc.get("results", {})
        if results.get("channel_labels"):
            turns = _from_channel_labels(results, layout_map)
        elif results.get("speaker_labels"):
            turns = _from_speaker_labels(results, layout_map)
        else:
            # No diarisation at all. Still usable, but say so, because the
            # summary quality drops sharply and the dashboard should know.
            text = (results.get("transcripts") or [{}])[0].get("transcript", "")
            turns = [("SPEAKER", text, 0.0, 0.0)]
        analytics = {}

    turns = _merge(turns)

    # Talk-time metrics, free, from timestamps we already have.
    talk = {}
    for spk, _text, start, end in turns:
        talk[spk] = talk.get(spk, 0.0) + max(0.0, end - start)
    duration = max((end for _s, _t, _st, end in turns), default=0.0)
    silence = max(0.0, duration - sum(talk.values()))

    dialogue = "\n".join(f"{spk}: {scrub(text)}" for spk, text, _s, _e in turns)
    truncated = False
    if len(dialogue) > MAX_TRANSCRIPT_CHARS:
        dialogue = dialogue[:MAX_TRANSCRIPT_CHARS]
        truncated = True

    word_count = len(dialogue.split())
    quality_hint = (
        "unusable" if word_count < 15 else "poor" if word_count < 60 else "ok"
    )

    dialogue_key = f"dialogue/{call_id}/dialogue.txt"
    client("s3").put_object(
        Bucket=DATA_BUCKET,
        Key=dialogue_key,
        Body=dialogue.encode("utf-8"),
        ContentType="text/plain; charset=utf-8",
    )

    # NB: the dialogue text itself is deliberately NOT returned in the state
    # machine payload. Step Functions caps a payload at 256 KB and a long call
    # would blow that; the next step reads the text from S3 by key instead.
    payload = {
        "call_id": call_id,
        "dialogue_s3_key": dialogue_key,
        "turn_count": len(turns),
        "word_count": word_count,
        "truncated": truncated,
        "quality_hint": quality_hint,
        "metrics": {
            "duration_seconds": round(duration, 1),
            "agent_talk_seconds": round(talk.get("AGENT", 0.0), 1),
            "customer_talk_seconds": round(talk.get("CUSTOMER", 0.0), 1),
            "silence_seconds": round(silence, 1),
            "agent_talk_ratio": round(talk.get("AGENT", 0.0) / duration, 3) if duration else None,
        },
        "aws_analytics": analytics,
    }
    put_json(DATA_BUCKET, f"dialogue/{call_id}/prepared.json", payload)

    log_event(
        "transcript_prepared",
        call_id=call_id,
        turns=len(turns),
        words=word_count,
        duration=duration,
        quality=quality_hint,
    )

    out = dict(event)
    out["prepared"] = payload
    return out
