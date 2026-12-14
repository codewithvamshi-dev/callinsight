#!/usr/bin/env python3
"""
Build realistic dual-channel call recordings with Amazon Polly and upload them,
which triggers the pipeline.

Why dual-channel: a real telephony recorder captures the agent leg and the
customer leg separately, and that is how Transcribe gets perfect speaker
separation for free. This script writes the agent on channel 0 (left) and the
customer on channel 1 (right), exactly as a Genesys or Amazon Connect recording
would, so what you test is what you would run.

Audio is 8 kHz 16-bit PCM in a WAV container. 8 kHz because that is what
narrowband telephony actually gives you - generating pristine 24 kHz studio
audio would flatter the ASR and hide the word-error-rate you will really see.

Cost per call: Polly standard voices are $4 per million characters, so twelve
calls is roughly two cents. Transcribe at $0.024/minute on ~1 minute of
synthesised audio each is about thirty cents for the set. Bedrock on a short
call with a small model is well under a cent each.

Usage
  python3 scripts/generate_test_calls.py                      # write WAVs locally
  python3 scripts/generate_test_calls.py --upload             # write + upload (runs the pipeline)
  python3 scripts/generate_test_calls.py --count 3 --upload
  python3 scripts/generate_test_calls.py --only CALL-0008 --upload
  python3 scripts/generate_test_calls.py --mono --upload       # test speaker-diarisation mode
"""

import argparse
import os
import pathlib
import subprocess
import sys
import wave

import boto3

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from call_scripts import CALLS  # noqa: E402

SAMPLE_RATE = 8000
SAMPLE_WIDTH = 2  # 16-bit

# Two distinguishable voices. Neural voices sound better but cost 4x; standard
# is plenty for exercising a pipeline.
AGENT_VOICE = os.environ.get("AGENT_VOICE", "Joanna")
CUSTOMER_VOICE = os.environ.get("CUSTOMER_VOICE", "Matthew")
ENGINE = os.environ.get("POLLY_ENGINE", "standard")


def synth(polly, text, voice):
    """One Polly call -> raw 8 kHz mono PCM bytes."""
    resp = polly.synthesize_speech(
        Text=text,
        VoiceId=voice,
        Engine=ENGINE,
        OutputFormat="pcm",
        SampleRate=str(SAMPLE_RATE),
    )
    return resp["AudioStream"].read()


def silence(ms):
    return b"\x00" * int(SAMPLE_RATE * SAMPLE_WIDTH * ms / 1000)


def build_stereo(turns_pcm):
    """
    Interleave turns into a two-channel track: agent left, customer right.
    Each speaker's channel holds silence while the other is talking, which is
    exactly the shape of a real two-leg recording.
    """
    left, right = b"", b""
    for speaker, pcm in turns_pcm:
        pad = silence(120)  # small natural gap between turns
        hush = b"\x00" * len(pcm)
        if speaker == "AGENT":
            left += pcm + pad
            right += hush + pad
        else:
            right += pcm + pad
            left += hush + pad
    n = min(len(left), len(right))
    n -= n % SAMPLE_WIDTH
    return interleave(left[:n], right[:n])


def interleave(left, right):
    """Pure-stdlib stereo interleave of two equal-length mono PCM buffers."""
    out = bytearray(len(left) * 2)
    out[0::4] = left[0::2]
    out[1::4] = left[1::2]
    out[2::4] = right[0::2]
    out[3::4] = right[1::2]
    return bytes(out)


def build_mono(turns_pcm):
    out = b""
    for _speaker, pcm in turns_pcm:
        out += pcm + silence(150)
    return out


def write_wav(path, pcm, channels):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(SAMPLE_WIDTH)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=len(CALLS))
    ap.add_argument("--only", action="append", default=[], help="call id, repeatable")
    ap.add_argument("--out", default="build/test-calls")
    ap.add_argument("--upload", action="store_true", help="upload to the pipeline bucket")
    ap.add_argument("--bucket", default=os.environ.get("DATA_BUCKET", ""))
    ap.add_argument("--region", default=os.environ.get("AWS_REGION", "us-east-1"))
    ap.add_argument("--mono", action="store_true", help="single channel, for AUDIO_LAYOUT=speaker")
    ap.add_argument("--date", default=None, help="prefix date, defaults to today UTC")
    args = ap.parse_args()

    from datetime import datetime, timezone
    day = args.date or datetime.now(timezone.utc).strftime("%Y-%m-%d")

    bucket = args.bucket
    if args.upload and not bucket:
        try:
            bucket = subprocess.check_output(
                ["terraform", "-chdir=infra", "output", "-raw", "data_bucket"],
                text=True,
            ).strip()
        except Exception:
            sys.exit("Could not determine the bucket. Pass --bucket or set DATA_BUCKET.")

    polly = boto3.client("polly", region_name=args.region)
    s3 = boto3.client("s3", region_name=args.region) if args.upload else None

    outdir = pathlib.Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)

    selected = [c for c in CALLS if not args.only or c["id"] in args.only][: args.count]
    total_chars = 0

    for call in selected:
        print(f"synthesising {call['id']} ({len(call['turns'])} turns)...", flush=True)
        turns_pcm = []
        for speaker, text in call["turns"]:
            total_chars += len(text)
            voice = AGENT_VOICE if speaker == "AGENT" else CUSTOMER_VOICE
            turns_pcm.append((speaker, synth(polly, text, voice)))

        if args.mono:
            pcm, channels = build_mono(turns_pcm), 1
        else:
            pcm, channels = build_stereo(turns_pcm), 2

        path = outdir / f"{call['id']}.wav"
        write_wav(path, pcm, channels)
        secs = len(pcm) / (SAMPLE_RATE * SAMPLE_WIDTH * channels)
        print(f"  wrote {path}  {secs:.1f}s  {channels}ch  {path.stat().st_size/1024:.0f} KB")

        if args.upload:
            key = f"audio/{day}/{call['id']}.wav"
            s3.put_object(
                Bucket=bucket,
                Key=key,
                Body=path.read_bytes(),
                ContentType="audio/wav",
                # Call metadata travels with the object. In production this
                # comes from the CTI/contact-centre platform, not from a script,
                # but the mechanism is the same: the pipeline should never have
                # to guess which agent or queue a recording belongs to.
                Metadata={
                    "call-id": call["id"],
                    "agent-id": call["agent"],
                    "queue": call["queue"],
                },
            )
            print(f"  uploaded s3://{bucket}/{key}  -> pipeline triggered")

    print(f"\n{len(selected)} calls, ~{total_chars:,} Polly characters "
          f"(about ${total_chars * 4 / 1_000_000:.3f} at standard-voice pricing)")
    if args.upload:
        print("\nWatch them process:")
        print(f"  aws stepfunctions list-executions --region {args.region} \\")
        print("    --state-machine-arn $(terraform -chdir=infra output -raw state_machine_arn) \\")
        print("    --max-results 20 --query 'executions[].{name:name,status:status}' --output table")
    else:
        print("\nNothing uploaded. Add --upload to run them through the pipeline.")


if __name__ == "__main__":
    main()
