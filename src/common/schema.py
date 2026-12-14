"""
The contract between the LLM and everything downstream.

This is passed to Bedrock as a *tool* definition and the model is forced to call
it (toolChoice). That is the difference between "please reply in JSON" (which
fails a few times in every thousand calls and takes your pipeline with it) and a
schema the runtime enforces. Every enum here comes from taxonomy.py, so the
dashboard's GROUP BY can never fragment.

Two outputs, deliberately separated:
  * `summary` / `reason_for_call` / `action_items` -> prose for the agent's
    wrap-up note. A human reads this.
  * everything else -> structured columns for the warehouse. A dashboard reads
    this. It never has to parse prose.
"""

from . import taxonomy

TOOL_NAME = "emit_call_analysis"

ANALYSIS_SCHEMA = {
    "type": "object",
    "properties": {
        # ---------- agent-facing wrap-up note ----------
        "summary": {
            "type": "string",
            "description": (
                "The agent's wrap-up note, 3-6 sentences of plain prose. Cover: why "
                "the customer called, what was verified or checked, what the agent "
                "did, what was agreed, and what happens next. Write it in the third "
                "person ('The customer called about...'). State only what was said "
                "on the call. Never invent an account number, a date, a dollar "
                "amount or a policy."
            ),
        },
        "reason_for_call": {
            "type": "string",
            "description": "One sentence, the customer's own stated reason for calling.",
        },
        "resolution_detail": {
            "type": "string",
            "description": "One or two sentences on how the call ended and what was promised.",
        },
        "action_items": {
            "type": "array",
            "description": (
                "Concrete follow-ups that were actually stated on the call. Empty "
                "array if none were stated. Do not invent routine next steps."
            ),
            "items": {
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "enum": taxonomy.ACTION_OWNERS},
                    "description": {"type": "string"},
                    "due": {
                        "type": "string",
                        "description": "Timeframe as stated on the call, e.g. '3-5 business days'. Empty string if not stated.",
                    },
                },
                "required": ["owner", "description", "due"],
            },
        },

        # ---------- classification for the dashboard ----------
        "primary_category": {"type": "string", "enum": taxonomy.PRIMARY_CATEGORIES},
        "primary_subcategory": {"type": "string", "enum": taxonomy.ALL_SUBCATEGORIES},
        "secondary_categories": {
            "type": "array",
            "description": "Other topics genuinely discussed. Calls often cover two. Empty array is fine.",
            "items": {"type": "string", "enum": taxonomy.PRIMARY_CATEGORIES},
        },
        "products": {
            "type": "array",
            "description": "Products or channels involved. Use 'unknown' only if truly unclear.",
            "items": {"type": "string", "enum": taxonomy.PRODUCTS},
        },
        "resolution_status": {"type": "string", "enum": taxonomy.RESOLUTION_STATUSES},
        "first_contact_resolution": {
            "type": "boolean",
            "description": "True only if the customer's issue was fully handled on this call with no follow-up required.",
        },
        "repeat_contact": {
            "type": "boolean",
            "description": "True if the customer said they had called or contacted the bank about this before.",
        },

        # ---------- key information extraction ----------
        "entities": {
            "type": "object",
            "properties": {
                "amounts": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "value": {"type": "number"},
                            "currency": {"type": "string"},
                            "context": {"type": "string"},
                        },
                        "required": ["value", "currency", "context"],
                    },
                },
                "dates_mentioned": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "date_text": {"type": "string"},
                            "context": {"type": "string"},
                        },
                        "required": ["date_text", "context"],
                    },
                },
                "merchants_or_organizations": {"type": "array", "items": {"type": "string"}},
                "reference_numbers": {
                    "type": "array",
                    "description": "Case, dispute, claim or confirmation numbers given on the call. Never account or card numbers.",
                    "items": {"type": "string"},
                },
            },
            "required": ["amounts", "dates_mentioned", "merchants_or_organizations", "reference_numbers"],
        },

        # ---------- experience + quality ----------
        "customer_sentiment_overall": {"type": "string", "enum": taxonomy.SENTIMENTS},
        "customer_sentiment_trend": {"type": "string", "enum": taxonomy.SENTIMENT_TRENDS},
        "escalation_requested": {
            "type": "boolean",
            "description": "True if the customer asked for a supervisor, manager or to escalate.",
        },
        "complaint_expressed": {
            "type": "boolean",
            "description": (
                "True only if the customer expressed dissatisfaction with the bank, "
                "a product, a fee or an employee in terms a compliance team would "
                "log as a complaint. Mere frustration with a situation is not a "
                "complaint."
            ),
        },
        "complaint_quote": {
            "type": "string",
            "description": "The customer's own words that make it a complaint, verbatim. Empty string if complaint_expressed is false.",
        },
        "agent_quality": {
            "type": "object",
            "properties": {
                "greeting_and_identification": {"type": "boolean"},
                "verified_customer_identity": {"type": "boolean"},
                "empathy_1_to_5": {"type": "integer", "minimum": 1, "maximum": 5},
                "resolution_clarity_1_to_5": {"type": "integer", "minimum": 1, "maximum": 5},
                "set_clear_next_steps": {"type": "boolean"},
                "coaching_note": {
                    "type": "string",
                    "description": "One short, specific, constructive observation for the agent's coach. Empty string if nothing notable.",
                },
            },
            "required": [
                "greeting_and_identification",
                "verified_customer_identity",
                "empathy_1_to_5",
                "resolution_clarity_1_to_5",
                "set_clear_next_steps",
                "coaching_note",
            ],
        },

        # ---------- regulated-industry flags ----------
        "compliance_flags": {
            "type": "array",
            "description": (
                "Regulatory triggers present in the call. Use ['none'] when there "
                "are none. Be inclusive here: a missed flag costs the bank more "
                "than an extra one, which a human reviews and clears."
            ),
            "items": {"type": "string", "enum": taxonomy.COMPLIANCE_FLAGS},
        },
        "vulnerability_indicators": {
            "type": "array",
            "items": {"type": "string", "enum": taxonomy.VULNERABILITY_INDICATORS},
        },

        # ---------- self-assessment, drives the review queue ----------
        "confidence": {
            "type": "number",
            "minimum": 0,
            "maximum": 1,
            "description": (
                "Your confidence that this analysis reflects the call. Lower it when "
                "the transcript is short, garbled, heavily redacted, cuts off, or "
                "when the caller's intent never became clear."
            ),
        },
        "needs_human_review": {
            "type": "boolean",
            "description": "True when confidence is low, the transcript is poor, or a compliance flag is set.",
        },
        "review_reason": {"type": "string", "description": "Why, in one line. Empty string if not needed."},
        "transcript_quality": {
            "type": "string",
            "enum": ["good", "fair", "poor", "unusable"],
        },
    },
    "required": [
        "summary",
        "reason_for_call",
        "resolution_detail",
        "action_items",
        "primary_category",
        "primary_subcategory",
        "secondary_categories",
        "products",
        "resolution_status",
        "first_contact_resolution",
        "repeat_contact",
        "entities",
        "customer_sentiment_overall",
        "customer_sentiment_trend",
        "escalation_requested",
        "complaint_expressed",
        "complaint_quote",
        "agent_quality",
        "compliance_flags",
        "vulnerability_indicators",
        "confidence",
        "needs_human_review",
        "review_reason",
        "transcript_quality",
    ],
}

TOOL_CONFIG = {
    "tools": [
        {
            "toolSpec": {
                "name": TOOL_NAME,
                "description": (
                    "Record the structured analysis of one customer service call. "
                    "Call this exactly once."
                ),
                "inputSchema": {"json": ANALYSIS_SCHEMA},
            }
        }
    ],
    "toolChoice": {"tool": {"name": TOOL_NAME}},
}
