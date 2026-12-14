"""
Offline tests for the pipeline handlers. No AWS, no network, no credentials.

These cover the parts that break quietly: transcript parsing (both Transcribe
output shapes), the redaction safety net, the state payload contract between
steps, the compliance escalation rule, and the dashboard aggregation.

    python3 -m pytest tests/ -q      (or:  python3 tests/test_pipeline.py)
"""

import json
import os
import pathlib
import sys
import types
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("DATA_BUCKET", "test-bucket")
os.environ.setdefault("TABLE_NAME", "test-table")
os.environ.setdefault("MODEL_ID", "test-model")
os.environ.setdefault("ESCALATION_MODEL_ID", "test-model")
os.environ.setdefault("AWS_REGION", "us-east-1")

from common import schema, taxonomy  # noqa: E402


# --------------------------------------------------------------- fake AWS ---
class FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, **kw):
        self.objects[(Bucket, Key)] = Body if isinstance(Body, bytes) else Body.encode()
        return {}

    def get_object(self, Bucket, Key):
        return {"Body": types.SimpleNamespace(read=lambda: self.objects[(Bucket, Key)])}


class FakeTable:
    def __init__(self):
        self.items = {}

    def put_item(self, Item):
        self.items[(Item["pk"], Item["sk"])] = Item

    def get_item(self, Key):
        it = self.items.get((Key["pk"], Key["sk"]))
        return {"Item": it} if it else {}

    def query(self, **kw):
        return {"Items": list(self.items.values())}

    def update_item(self, **kw):
        return {}


class FakeDynamoResource:
    def __init__(self, table):
        self._t = table

    def Table(self, _name):
        return self._t


import contextlib  # noqa: E402

# The handlers do `from common.util import client, resource`, which copies the
# reference at import time. Patching common.util alone therefore misses any
# module imported earlier, so patch every already-loaded handler module too.
_HANDLER_MODULES = [
    "common.util",
    "start_transcription.handler", "check_transcription.handler",
    "prepare_transcript.handler", "analyze_call.handler",
    "persist_results.handler", "api.handler",
]


@contextlib.contextmanager
def fake_env(s3, table, bedrock=None, sns=None):
    """Swap every AWS client/resource factory for an in-memory fake."""
    def client(service, **kw):
        if service == "s3":
            return s3
        if service == "bedrock-runtime":
            return bedrock
        if service == "sns":
            return sns if sns is not None else mock.MagicMock()
        return mock.MagicMock()

    fake_client = mock.MagicMock(side_effect=client)
    fake_resource = mock.MagicMock(side_effect=lambda s: FakeDynamoResource(table))

    with contextlib.ExitStack() as stack:
        for name in _HANDLER_MODULES:
            mod = sys.modules.get(name)
            if mod is None:
                continue
            if hasattr(mod, "client"):
                stack.enter_context(mock.patch.object(mod, "client", fake_client))
            if hasattr(mod, "resource"):
                stack.enter_context(mock.patch.object(mod, "resource", fake_resource))
        # And common.util itself, so helpers like put_json/get_json follow suit
        # even in a module imported after this context opened.
        import common.util as _cu
        stack.enter_context(mock.patch.object(_cu, "client", fake_client))
        stack.enter_context(mock.patch.object(_cu, "resource", fake_resource))
        yield


# ---------------------------------------------------------------- fixtures --
def transcribe_channel_output():
    """A standard Transcribe job with ChannelIdentification, trimmed to shape."""
    def words(ch, start, text):
        out, t = [], start
        for w in text.split():
            out.append({
                "channel_label": ch,
                "start_time": f"{t:.2f}",
                "end_time": f"{t + 0.3:.2f}",
                "alternatives": [{"content": w, "confidence": "0.99"}],
                "type": "pronunciation",
            })
            t += 0.35
        return out

    ch0 = words("ch_0", 0.0, "Thank you for calling my name is Dana how can I help")
    ch1 = words("ch_1", 5.0, "I was charged a thirty six dollar fee on card 4111111111111111")
    ch0b = words("ch_0", 12.0, "I can refund that for you today")

    return {
        "jobName": "CALL-0001-standard",
        "results": {
            "transcripts": [{"transcript": "..."}],
            "channel_labels": {
                "channels": [
                    {"channel_label": "ch_0", "items": ch0 + ch0b},
                    {"channel_label": "ch_1", "items": ch1},
                ],
                "number_of_channels": 2,
            },
        },
    }


def call_analytics_output():
    return {
        "Transcript": [
            {"ParticipantRole": "AGENT", "Content": "Fraud department, this is Marcus.",
             "BeginOffsetMillis": 0, "EndOffsetMillis": 2500},
            {"ParticipantRole": "CUSTOMER", "Content": "Someone used my card for 592 dollars.",
             "BeginOffsetMillis": 2600, "EndOffsetMillis": 6000},
        ],
        "ConversationCharacteristics": {"Sentiment": {"OverallSentiment": {"CUSTOMER": -2.1}}},
    }


VALID_ANALYSIS = {
    "summary": "The customer called about a thirty-six dollar fee applied to their account and the agent agreed to refund it on the call after confirming it was the first occurrence in twelve months.",
    "reason_for_call": "Unexpected overdraft fee.",
    "resolution_detail": "Agent approved a courtesy refund.",
    "action_items": [{"owner": "bank", "description": "Process refund", "due": "2 business days"}],
    "primary_category": "billing_and_fees",
    "primary_subcategory": "overdraft_or_nsf_fee",
    "secondary_categories": [],
    "products": ["checking"],
    "resolution_status": "resolved_on_call",
    "first_contact_resolution": True,
    "repeat_contact": False,
    "entities": {"amounts": [{"value": 36.0, "currency": "USD", "context": "overdraft fee"}],
                 "dates_mentioned": [], "merchants_or_organizations": [], "reference_numbers": []},
    "customer_sentiment_overall": "neutral",
    "customer_sentiment_trend": "improved",
    "escalation_requested": False,
    "complaint_expressed": False,
    "complaint_quote": "",
    "agent_quality": {"greeting_and_identification": True, "verified_customer_identity": True,
                      "empathy_1_to_5": 4, "resolution_clarity_1_to_5": 5,
                      "set_clear_next_steps": True, "coaching_note": ""},
    "compliance_flags": ["none"],
    "vulnerability_indicators": ["none"],
    "confidence": 0.91,
    "needs_human_review": False,
    "review_reason": "",
    "transcript_quality": "good",
}


def bedrock_returning(analysis):
    br = mock.MagicMock()
    br.converse.return_value = {
        "output": {"message": {"content": [
            {"toolUse": {"name": schema.TOOL_NAME, "input": analysis}}
        ]}},
        "usage": {"inputTokens": 1800, "outputTokens": 640},
    }
    return br


# ------------------------------------------------------------------ tests ---
def test_schema_enums_are_closed():
    props = schema.ANALYSIS_SCHEMA["properties"]
    assert props["primary_category"]["enum"] == taxonomy.PRIMARY_CATEGORIES
    assert set(props["primary_subcategory"]["enum"]) == set(taxonomy.ALL_SUBCATEGORIES)
    # Every required field must actually be defined.
    for k in schema.ANALYSIS_SCHEMA["required"]:
        assert k in props, f"required but undefined: {k}"
    assert schema.TOOL_CONFIG["toolChoice"]["tool"]["name"] == schema.TOOL_NAME


def test_every_subcategory_belongs_to_exactly_one_category():
    seen = {}
    for cat, subs in taxonomy.SUBCATEGORIES.items():
        for s in subs:
            assert s not in seen, f"{s} appears under {cat} and {seen[s]}"
            seen[s] = cat


def test_prepare_transcript_channel_mode():
    from prepare_transcript import handler as prep

    s3 = FakeS3()
    s3.objects[("test-bucket", "transcripts/CALL-0001/transcript.json")] = json.dumps(
        transcribe_channel_output()).encode()

    event = {
        "call_id": "CALL-0001",
        "key": "audio/2026-10-24/CALL-0001.wav",
        "transcription": {
            "transcript_uri": "https://s3.us-east-1.amazonaws.com/test-bucket/transcripts/CALL-0001/transcript.json"
        },
    }
    with fake_env(s3, FakeTable()):
        out = prep.handler(event, None)

    p = out["prepared"]
    dialogue = s3.objects[("test-bucket", p["dialogue_s3_key"])].decode()

    assert "AGENT:" in dialogue and "CUSTOMER:" in dialogue
    # Turns must interleave in real time order, not channel order.
    assert dialogue.index("AGENT:") < dialogue.index("CUSTOMER:")
    assert dialogue.count("AGENT:") == 2, "consecutive same-speaker turns should merge, others should not"
    # The redaction safety net must have masked the card number.
    assert "4111111111111111" not in dialogue
    assert "[PII]" in dialogue
    # Payload contract: the text itself must NOT travel in the state payload.
    assert "dialogue" not in p
    assert p["metrics"]["duration_seconds"] > 0
    # ~35 words is a genuinely thin transcript, and the quality hint should say
    # so rather than flatter it. Only "unusable" skips the model entirely.
    assert p["quality_hint"] == "poor"
    assert p["word_count"] < 60


def test_prepare_transcript_call_analytics_mode():
    from prepare_transcript import handler as prep

    s3 = FakeS3()
    s3.objects[("test-bucket", "transcripts/CALL-0002/analytics.json")] = json.dumps(
        call_analytics_output()).encode()
    event = {
        "call_id": "CALL-0002",
        "key": "audio/2026-10-24/CALL-0002.wav",
        "transcription": {"transcript_uri": "s3://test-bucket/transcripts/CALL-0002/analytics.json"},
    }
    with fake_env(s3, FakeTable()):
        out = prep.handler(event, None)
    dialogue = s3.objects[("test-bucket", out["prepared"]["dialogue_s3_key"])].decode()
    assert dialogue.startswith("AGENT: Fraud department")
    assert "CUSTOMER: Someone used my card" in dialogue


def test_analyze_call_happy_path():
    from analyze_call import handler as an

    s3 = FakeS3()
    s3.objects[("test-bucket", "dialogue/CALL-0001/dialogue.txt")] = (
        b"AGENT: Hello how can I help\nCUSTOMER: I was charged a thirty six dollar fee I did not expect"
    )
    event = {
        "call_id": "CALL-0001",
        "received_at": "2026-10-24T18:00:00Z",
        "prepared": {"dialogue_s3_key": "dialogue/CALL-0001/dialogue.txt",
                     "quality_hint": "ok", "metrics": {"duration_seconds": 420.0}},
        "transcription": {"started_at": "2026-10-24T18:00:00Z"},
    }
    with fake_env(s3, FakeTable(), bedrock=bedrock_returning(dict(VALID_ANALYSIS))):
        out = an.handler(event, None)

    stored = json.loads(s3.objects[("test-bucket", "analysis/CALL-0001/analysis.json")])
    assert stored["primary_category"] == "billing_and_fees"
    assert stored["_model"]["input_tokens"] == 1800
    assert stored["_model"]["prompt_version"]
    assert stored["needs_human_review"] is False
    assert out["analysis_s3_key"] == "analysis/CALL-0001/analysis.json"
    # Only a small preview travels onward, not the whole analysis.
    assert set(out["analysis_preview"]) == {"primary_category", "needs_human_review", "compliance_flags"}


def test_compliance_flag_always_forces_human_review():
    """Even a confident model does not get to auto-accept a regulatory trigger."""
    from analyze_call import handler as an

    flagged = dict(VALID_ANALYSIS)
    flagged["compliance_flags"] = ["reg_e_unauthorized_eft_claim"]
    flagged["confidence"] = 0.99
    flagged["needs_human_review"] = False

    s3 = FakeS3()
    s3.objects[("test-bucket", "dialogue/X/dialogue.txt")] = b"AGENT: hi\nCUSTOMER: fraud on my card"
    event = {"call_id": "X", "received_at": "2026-10-24T18:00:00Z",
             "prepared": {"dialogue_s3_key": "dialogue/X/dialogue.txt", "quality_hint": "ok",
                          "metrics": {"duration_seconds": 300.0}},
             "transcription": {"started_at": ""}}
    with fake_env(s3, FakeTable(), bedrock=bedrock_returning(flagged)):
        an.handler(event, None)
    stored = json.loads(s3.objects[("test-bucket", "analysis/X/analysis.json")])
    assert stored["needs_human_review"] is True
    assert "compliance" in stored["review_reason"]


def test_silent_call_never_reaches_the_model():
    """A recording with no speech must be described as such, not invented."""
    from analyze_call import handler as an

    s3 = FakeS3()
    s3.objects[("test-bucket", "dialogue/S/dialogue.txt")] = b"AGENT: Hello? Hello?"
    br = bedrock_returning(dict(VALID_ANALYSIS))
    event = {"call_id": "S", "received_at": "2026-10-24T18:00:00Z",
             "prepared": {"dialogue_s3_key": "dialogue/S/dialogue.txt", "quality_hint": "unusable",
                          "metrics": {"duration_seconds": 8.0}},
             "transcription": {"started_at": ""}}
    with fake_env(s3, FakeTable(), bedrock=br):
        an.handler(event, None)

    br.converse.assert_not_called()
    stored = json.loads(s3.objects[("test-bucket", "analysis/S/analysis.json")])
    assert stored["transcript_quality"] == "unusable"
    assert stored["primary_subcategory"] == "test_or_silent_call"


def test_invalid_subcategory_pairing_is_flagged_not_dropped():
    from analyze_call import handler as an

    bad = dict(VALID_ANALYSIS)
    bad["primary_category"] = "billing_and_fees"
    bad["primary_subcategory"] = "pin_reset"  # belongs to card_services

    s3 = FakeS3()
    s3.objects[("test-bucket", "dialogue/B/dialogue.txt")] = b"AGENT: hi\nCUSTOMER: a fee I did not expect at all"
    event = {"call_id": "B", "received_at": "2026-10-24T18:00:00Z",
             "prepared": {"dialogue_s3_key": "dialogue/B/dialogue.txt", "quality_hint": "ok",
                          "metrics": {"duration_seconds": 100.0}},
             "transcription": {"started_at": ""}}
    with fake_env(s3, FakeTable(), bedrock=bedrock_returning(bad)):
        an.handler(event, None)
    stored = json.loads(s3.objects[("test-bucket", "analysis/B/analysis.json")])
    assert "subcategory_does_not_belong_to_category" in stored["validation_issues"]
    assert stored["needs_human_review"] is True


def test_persist_writes_hot_and_cold_paths():
    from persist_results import handler as per

    s3, table, sns = FakeS3(), FakeTable(), mock.MagicMock()
    analysis = dict(VALID_ANALYSIS)
    analysis["_model"] = {"model_id": "test-model", "prompt_version": "v1",
                          "input_tokens": 1800, "output_tokens": 640, "latency_ms": 2200}
    s3.objects[("test-bucket", "analysis/CALL-0001/analysis.json")] = json.dumps(analysis).encode()

    event = {
        "call_id": "CALL-0001",
        "received_at": "2026-10-24T18:00:00Z",
        "analysis_s3_key": "analysis/CALL-0001/analysis.json",
        "media_uri": "s3://test-bucket/audio/2026-10-24/CALL-0001.wav",
        "agent_id": "A-1042", "queue": "retail-deposits",
        "transcription": {"transcript_uri": "https://..."},
        "prepared": {"dialogue_s3_key": "dialogue/CALL-0001/dialogue.txt", "turn_count": 14,
                     "word_count": 210,
                     "metrics": {"duration_seconds": 420.0, "agent_talk_seconds": 220.0,
                                 "customer_talk_seconds": 150.0, "silence_seconds": 50.0,
                                 "agent_talk_ratio": 0.52}},
    }
    with mock.patch.dict(os.environ, {"COMPLIANCE_TOPIC_ARN": "arn:aws:sns:::x"}), \
         fake_env(s3, table, sns=sns):
        # reload so the module picks up the patched env var
        import importlib
        importlib.reload(per)
        out = per.handler(event, None)

    item = table.items[("CALL#CALL-0001", "ANALYSIS")]
    assert item["gsi_date_pk"] == "DATE#2026-10-24"
    assert item["gsi_review_pk"] == "REVIEW#no"
    assert item["review_state"] == "auto_accepted"
    assert item["edited_summary"] is None, "the model's note must never be overwritten in place"
    assert ("test-bucket", "curated/dt=2026-10-24/CALL-0001.json") in s3.objects
    assert out["status"] == "DONE"
    sns.publish.assert_not_called()  # no flags on this call


def test_api_metrics_aggregation():
    from api import handler as api_h

    table = FakeTable()
    base = {
        "pk": "CALL#1", "sk": "ANALYSIS", "dt": "2026-10-24",
        "started_at": "2026-10-24T10:00:00Z", "primary_category": "billing_and_fees",
        "primary_subcategory": "unexpected_fee", "products": ["checking"],
        "sentiment": "negative", "resolution_status": "resolved_on_call",
        "first_contact_resolution": True, "escalation_requested": False,
        "complaint_expressed": True, "repeat_contact": False, "needs_human_review": True,
        "compliance_flags": ["cfpb_reportable_complaint"], "duration_seconds": 400.0,
        "empathy_score": 4, "llm_latency_ms": 2000, "input_tokens": 1800, "output_tokens": 600,
    }
    for i in range(3):
        row = dict(base)
        row["pk"] = f"CALL#{i}"
        table.items[(row["pk"], "ANALYSIS")] = row

    with fake_env(FakeS3(), table), mock.patch.dict(os.environ, {"API_SECRET": ""}):
        import importlib
        importlib.reload(api_h)
        resp = api_h.handler(
            {"rawPath": "/metrics", "requestContext": {"http": {"method": "GET"}},
             "queryStringParameters": {"from": "2026-10-24", "to": "2026-10-24"}, "headers": {}},
            None,
        )

    body = json.loads(resp["body"])
    assert resp["statusCode"] == 200
    assert body["total_calls"] > 0
    assert body["kpis"]["complaint_pct"] == 100.0
    assert body["kpis"]["fcr_pct"] == 100.0
    assert body["categories"][0]["key"] == "billing_and_fees"
    assert any(c["key"] == "cfpb_reportable_complaint" for c in body["compliance"])


def test_api_rejects_a_bad_key():
    from api import handler as api_h
    with fake_env(FakeS3(), FakeTable()), mock.patch.dict(os.environ, {"API_SECRET": "right"}):
        import importlib
        importlib.reload(api_h)
        resp = api_h.handler(
            {"rawPath": "/metrics", "requestContext": {"http": {"method": "GET"}},
             "headers": {"x-api-key": "wrong"}, "queryStringParameters": {}}, None)
    assert resp["statusCode"] == 401


def test_call_id_is_stable_and_safe():
    from common.util import call_id_from_key, media_format_from_key, sanitize_job_name
    assert call_id_from_key("audio/2026-10-24/CALL-0042.wav") == "CALL-0042"
    assert call_id_from_key("audio/2026-10-24/CALL-0042.MP3") == "CALL-0042"
    assert call_id_from_key("audio/x/weird name (1).wav") == "weird-name--1-"
    assert media_format_from_key("a/b.m4a") == "mp4"
    assert "/" not in sanitize_job_name("audio/2026/CALL 1.wav")


if __name__ == "__main__":
    passed = failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  PASS  {name}")
                passed += 1
            except Exception as e:
                import traceback
                print(f"  FAIL  {name}: {e}")
                traceback.print_exc()
                failed += 1
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
