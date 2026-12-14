"""Small shared helpers: logging, boto3 clients, S3 JSON, deterministic call ids."""

import json
import logging
import os
import re
import time
from decimal import Decimal

import boto3
from botocore.config import Config

LOG = logging.getLogger()
LOG.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

REGION = os.environ.get("AWS_REGION", "us-east-1")

# Retries matter more than anything else in this pipeline. Transcribe and
# Bedrock both throttle under burst, and the whole design assumes a transient
# failure is retried rather than dropped on the floor.
_BOTO_CFG = Config(
    retries={"max_attempts": 8, "mode": "adaptive"},
    read_timeout=120,
    connect_timeout=10,
)

_clients = {}


def client(service, **kwargs):
    key = (service, tuple(sorted(kwargs.items())))
    if key not in _clients:
        _clients[key] = boto3.client(service, region_name=REGION, config=_BOTO_CFG, **kwargs)
    return _clients[key]


def resource(service):
    key = ("resource:" + service, ())
    if key not in _clients:
        _clients[key] = boto3.resource(service, region_name=REGION, config=_BOTO_CFG)
    return _clients[key]


def log_event(msg, **fields):
    """Structured single-line JSON logs. CloudWatch Logs Insights can query these."""
    payload = {"msg": msg, "ts": int(time.time() * 1000)}
    payload.update(fields)
    LOG.info(json.dumps(payload, default=str))


def sanitize_job_name(raw: str) -> str:
    """
    Transcribe job names allow only [0-9a-zA-Z._-] and must be unique per account.
    Object keys contain slashes and often spaces, so they are never usable directly.
    """
    name = re.sub(r"[^0-9a-zA-Z._-]", "-", raw)
    return name[:180].strip("-") or "call"


def call_id_from_key(key: str) -> str:
    """
    Derive a stable call id from the object key: audio/2026-10-24/CALL-00042.wav
    -> CALL-00042. Stability is what makes the pipeline idempotent: the same
    object re-delivered produces the same call_id and overwrites rather than
    duplicating.
    """
    base = key.rsplit("/", 1)[-1]
    base = re.sub(r"\.(mp3|wav|m4a|flac|ogg|amr|webm|mp4)$", "", base, flags=re.I)
    return re.sub(r"[^0-9a-zA-Z._-]", "-", base) or "unknown"


def media_format_from_key(key: str) -> str:
    ext = key.rsplit(".", 1)[-1].lower() if "." in key else "wav"
    return {"m4a": "mp4", "mpeg": "mp3", "mpga": "mp3"}.get(ext, ext)


def put_json(bucket: str, key: str, obj) -> str:
    client("s3").put_object(
        Bucket=bucket,
        Key=key,
        Body=json.dumps(obj, default=str).encode("utf-8"),
        ContentType="application/json",
        ServerSideEncryption="aws:kms" if os.environ.get("KMS_KEY_ARN") else "AES256",
        **({"SSEKMSKeyId": os.environ["KMS_KEY_ARN"]} if os.environ.get("KMS_KEY_ARN") else {}),
    )
    return f"s3://{bucket}/{key}"


def get_json(bucket: str, key: str):
    body = client("s3").get_object(Bucket=bucket, Key=key)["Body"].read()
    return json.loads(body)


def to_dynamo(obj):
    """DynamoDB rejects float. Convert on the way in, nothing else changes."""
    if isinstance(obj, float):
        return Decimal(str(round(obj, 6)))
    if isinstance(obj, dict):
        return {k: to_dynamo(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [to_dynamo(v) for v in obj]
    return obj


def from_dynamo(obj):
    if isinstance(obj, Decimal):
        f = float(obj)
        return int(f) if f.is_integer() else f
    if isinstance(obj, dict):
        return {k: from_dynamo(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [from_dynamo(v) for v in obj]
    return obj
