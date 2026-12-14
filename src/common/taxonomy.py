"""
Closed issue taxonomy for the contact centre.

Why a closed enum and not free text:
an LLM left to invent category names will emit "billing issue", "billing
problem", "charge question" and "fee dispute" for the same call. The dashboard
then shows four thin bars instead of one tall one and the trend data is
worthless. Every classification field below is constrained to this list by the
tool schema in schema.py, so the model physically cannot return anything else.

How the taxonomy evolves: anything the model cannot place lands in
`other` / `other_unmapped`. Run scripts/review_unmapped.py monthly, cluster the
summaries in that bucket, and promote recurring clusters to real categories.
"""

PRIMARY_CATEGORIES = [
    "account_servicing",
    "billing_and_fees",
    "payments_and_transfers",
    "card_services",
    "fraud_and_disputes",
    "loans_and_credit",
    "digital_banking_support",
    "deposits_and_withdrawals",
    "statements_and_documents",
    "collections_and_hardship",
    "branch_and_atm",
    "new_account_and_onboarding",
    "closure_and_retention",
    "other",
]

# Flat sub-category list. Flat rather than nested because a nested schema makes
# the tool definition much harder for the model to satisfy, and because BI tools
# join a flat column far more cheaply. The prompt tells the model to pick a
# sub-category that belongs to the primary category it chose; persist_results
# validates that pairing and flags mismatches for review.
SUBCATEGORIES = {
    "account_servicing": [
        "address_or_contact_update",
        "name_change",
        "beneficiary_or_joint_owner",
        "account_balance_inquiry",
        "account_restriction_or_hold",
        "overdraft_protection_setup",
    ],
    "billing_and_fees": [
        "unexpected_fee",
        "monthly_maintenance_fee",
        "overdraft_or_nsf_fee",
        "late_fee",
        "fee_waiver_request",
        "interest_charge_question",
        "autopay_or_billing_setup",
    ],
    "payments_and_transfers": [
        "zelle_or_p2p_issue",
        "wire_transfer",
        "ach_or_direct_deposit",
        "bill_pay_failure",
        "transfer_between_accounts",
        "payment_not_posted",
        "stop_payment_request",
    ],
    "card_services": [
        "lost_or_stolen_card",
        "card_replacement_or_reissue",
        "card_activation",
        "pin_reset",
        "credit_limit_change",
        "travel_notice",
        "declined_transaction",
        "rewards_or_points",
    ],
    "fraud_and_disputes": [
        "unauthorized_transaction",
        "merchant_dispute",
        "account_takeover_or_phishing",
        "check_fraud",
        "identity_theft",
        "dispute_status_followup",
        "provisional_credit_question",
    ],
    "loans_and_credit": [
        "mortgage_servicing",
        "auto_loan_servicing",
        "personal_loan_servicing",
        "heloc_servicing",
        "payoff_quote",
        "escrow_or_tax_insurance",
        "rate_or_term_question",
        "application_status",
        "credit_report_or_score_dispute",
    ],
    "digital_banking_support": [
        "login_or_password_reset",
        "mfa_or_otp_problem",
        "mobile_app_error",
        "mobile_deposit_issue",
        "statement_download_problem",
        "alerts_or_notifications_setup",
    ],
    "deposits_and_withdrawals": [
        "deposit_hold_or_availability",
        "large_withdrawal_request",
        "cashiers_check_or_money_order",
        "returned_deposit_item",
        "cd_maturity_or_renewal",
    ],
    "statements_and_documents": [
        "statement_copy_request",
        "tax_document_request",
        "proof_of_funds_or_verification_letter",
        "document_upload_problem",
    ],
    "collections_and_hardship": [
        "past_due_payment",
        "payment_arrangement_request",
        "hardship_or_forbearance",
        "charge_off_or_recovery",
        "repossession_or_foreclosure_question",
    ],
    "branch_and_atm": [
        "branch_hours_or_location",
        "atm_cash_not_dispensed",
        "atm_deposit_error",
        "appointment_scheduling",
        "safe_deposit_box",
    ],
    "new_account_and_onboarding": [
        "open_new_account",
        "product_eligibility_question",
        "promotion_or_bonus_question",
        "funding_a_new_account",
        "kyc_or_document_verification",
    ],
    "closure_and_retention": [
        "close_account_request",
        "competitor_or_rate_shopping",
        "cancel_product_or_service",
        "win_back_or_retention_offer",
    ],
    "other": [
        "general_information",
        "wrong_department_misroute",
        "test_or_silent_call",
        "other_unmapped",
    ],
}

ALL_SUBCATEGORIES = sorted({s for v in SUBCATEGORIES.values() for s in v})

PRODUCTS = [
    "checking",
    "savings",
    "money_market",
    "cd",
    "credit_card",
    "debit_card",
    "mortgage",
    "home_equity",
    "auto_loan",
    "personal_loan",
    "student_loan",
    "business_banking",
    "wealth_or_investment",
    "zelle",
    "online_or_mobile_banking",
    "atm",
    "other",
    "unknown",
]

RESOLUTION_STATUSES = [
    "resolved_on_call",
    "pending_customer_action",
    "pending_bank_action",
    "escalated",
    "transferred",
    "unresolved",
    "follow_up_scheduled",
]

SENTIMENTS = ["very_negative", "negative", "neutral", "positive", "very_positive"]
SENTIMENT_TRENDS = ["improved", "stable", "worsened"]

# Regulatory triggers. These are the fields that make this a *bank* project
# rather than a generic summariser: each one has a downstream clock or a
# reporting obligation attached, so a false negative here costs more than a
# slightly clumsy summary.
COMPLIANCE_FLAGS = [
    "reg_e_unauthorized_eft_claim",      # 10 business days to investigate
    "reg_z_billing_error_notice",        # credit card billing error
    "fcra_credit_report_dispute",        # 30 days
    "fdcpa_collection_contact_issue",
    "cfpb_reportable_complaint",         # formal complaint language
    "scra_or_mla_servicemember",
    "reg_cc_funds_availability",
    "hardship_or_loss_mitigation_request",
    "elder_financial_exploitation_suspected",
    "udaap_risk_language",               # agent may have mis-stated terms
    "none",
]

VULNERABILITY_INDICATORS = [
    "financial_hardship",
    "bereavement",
    "medical_or_disability",
    "possible_cognitive_impairment",
    "limited_english_proficiency",
    "fraud_victim_distress",
    "none",
]

ACTION_OWNERS = ["agent", "customer", "back_office", "third_party", "none"]


def subcategory_matches(primary: str, sub: str) -> bool:
    """True when the sub-category belongs to the primary category."""
    return sub in SUBCATEGORIES.get(primary, [])
