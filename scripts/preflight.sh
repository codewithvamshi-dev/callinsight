#!/usr/bin/env bash
# Checks everything that can be checked before you spend a credit.
# Run this first. Every failure it reports is one you would otherwise hit
# halfway through `terraform apply`.
set -uo pipefail

REGION="${AWS_REGION:-us-east-1}"
MODEL_ID="${MODEL_ID:-us.anthropic.claude-3-5-haiku-20241022-v1:0}"
ESCALATION_MODEL_ID="${ESCALATION_MODEL_ID:-us.anthropic.claude-sonnet-4-20250514-v1:0}"

PASS=0
FAIL=0
ok()   { printf '  \033[32mOK\033[0m   %s\n' "$1"; PASS=$((PASS+1)); }
bad()  { printf '  \033[31mFAIL\033[0m %s\n' "$1"; FAIL=$((FAIL+1)); }
warn() { printf '  \033[33mWARN\033[0m %s\n' "$1"; }
head_() { printf '\n\033[1m%s\033[0m\n' "$1"; }

head_ "Local tooling"
for cmd in aws terraform python3 jq zip; do
  if command -v "$cmd" >/dev/null 2>&1; then
    ok "$cmd ($($cmd --version 2>&1 | head -1 | cut -c1-48))"
  else
    bad "$cmd is not installed"
  fi
done

if command -v terraform >/dev/null 2>&1; then
  TFV=$(terraform version -json 2>/dev/null | jq -r .terraform_version 2>/dev/null)
  [ -n "${TFV:-}" ] && ok "terraform version $TFV"
fi

head_ "AWS identity"
if IDENT=$(aws sts get-caller-identity --output json 2>/dev/null); then
  ACCT=$(echo "$IDENT" | jq -r .Account)
  ARN=$(echo "$IDENT" | jq -r .Arn)
  ok "account $ACCT"
  ok "identity $ARN"
else
  bad "aws sts get-caller-identity failed - run 'aws configure' first"
  echo; echo "Stopping: nothing else can be checked without credentials."; exit 1
fi
ok "region $REGION"

head_ "Service availability in $REGION"
if aws transcribe list-transcription-jobs --max-results 1 --region "$REGION" >/dev/null 2>&1; then
  ok "Amazon Transcribe reachable"
else
  bad "Transcribe call failed - check the region and your IAM permissions"
fi

if aws bedrock list-foundation-models --region "$REGION" >/dev/null 2>&1; then
  ok "Amazon Bedrock reachable"
else
  bad "Bedrock not reachable in $REGION - try us-east-1 or us-west-2"
fi

head_ "Bedrock model access (the step everyone forgets)"
# Model access is granted per account per region in the Bedrock console under
# "Model access". Terraform cannot do it for you, and an un-granted model fails
# at runtime with AccessDeniedException, not at deploy time.
check_model () {
  local mid="$1" label="$2"
  local body='{"messages":[{"role":"user","content":[{"text":"ping"}]}],"inferenceConfig":{"maxTokens":5}}'
  if aws bedrock-runtime converse \
        --region "$REGION" \
        --model-id "$mid" \
        --messages '[{"role":"user","content":[{"text":"ping"}]}]' \
        --inference-config '{"maxTokens":5}' >/dev/null 2>/tmp/bedrock_err.txt; then
    ok "$label invocable: $mid"
  else
    if grep -qi "AccessDenied\|not authorized\|don't have access" /tmp/bedrock_err.txt; then
      bad "$label NOT granted: $mid"
      echo "       Open the Bedrock console -> Model access -> enable it, then re-run."
      echo "       https://${REGION}.console.aws.amazon.com/bedrock/home?region=${REGION}#/modelaccess"
    elif grep -qi "ValidationException\|invalid\|could not be found" /tmp/bedrock_err.txt; then
      bad "$label id not valid in $REGION: $mid"
      echo "       List what you can use:"
      echo "         aws bedrock list-inference-profiles --region $REGION \\"
      echo "           --query 'inferenceProfileSummaries[].inferenceProfileId' --output table"
    else
      warn "$label check inconclusive: $(head -c 200 /tmp/bedrock_err.txt)"
    fi
  fi
}
check_model "$MODEL_ID" "first-pass model"
if [ "$ESCALATION_MODEL_ID" != "$MODEL_ID" ]; then
  check_model "$ESCALATION_MODEL_ID" "escalation model"
fi

head_ "Quotas worth knowing before you load-test"
aws service-quotas get-service-quota --service-code transcribe \
  --quota-code L-8391BF27 --region "$REGION" \
  --query 'Quota.{name:QuotaName,value:Value}' --output text 2>/dev/null \
  && ok "Transcribe concurrent job quota read" \
  || warn "could not read the Transcribe quota (harmless; default is 100-250 concurrent jobs)"

head_ "Cost guard"
if aws budgets describe-budgets --account-id "$ACCT" >/dev/null 2>&1; then
  ok "Budgets API reachable (the stack creates a monthly budget alarm)"
else
  warn "Budgets API not reachable; set monthly_budget_usd=0 handling aside and watch Cost Explorer manually"
fi

printf '\n\033[1m%s\033[0m\n' "Result: $PASS passed, $FAIL failed"
if [ "$FAIL" -gt 0 ]; then
  echo "Fix the failures above before running ./scripts/deploy.sh."
  exit 1
fi
echo "Ready. Next: ./scripts/deploy.sh"
