#!/usr/bin/env bash
# One command, start to finish.
#   ./scripts/deploy.sh                 plan + apply with defaults
#   ./scripts/deploy.sh plan            plan only, change nothing
#   AWS_REGION=us-west-2 ./scripts/deploy.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

ACTION="${1:-apply}"
REGION="${AWS_REGION:-us-east-1}"

say() { printf '\n\033[1;36m==> %s\033[0m\n' "$1"; }

# ---------------------------------------------------------------------------
say "1/4  Building the dependency layer"
# Why a layer at all: the Lambda runtime's bundled boto3 is often too old for
# the Bedrock Converse API's toolConfig parameter. Pinning it here removes a
# whole class of runtime surprises.
rm -rf build/layer
mkdir -p build/layer/python
python3 -m pip install \
  --quiet --upgrade \
  --platform manylinux2014_x86_64 \
  --implementation cp \
  --python-version 3.12 \
  --only-binary=:all: \
  --target build/layer/python \
  -r requirements.txt
# Strip what the runtime does not need; smaller layer, faster cold start.
find build/layer/python -type d -name "__pycache__" -prune -exec rm -rf {} + 2>/dev/null || true
find build/layer/python -type d -name "tests" -prune -exec rm -rf {} + 2>/dev/null || true
find build/layer/python -type d -name "*.dist-info" -prune -exec rm -rf {} + 2>/dev/null || true
echo "    layer size: $(du -sh build/layer | cut -f1)"

# ---------------------------------------------------------------------------
say "2/4  terraform init"
terraform -chdir=infra init -input=false -upgrade

# ---------------------------------------------------------------------------
say "3/4  terraform ${ACTION}"
TF_ARGS=(-input=false -var "aws_region=${REGION}")
[ -f infra/terraform.tfvars ] && echo "    using infra/terraform.tfvars"

if [ "$ACTION" = "plan" ]; then
  terraform -chdir=infra plan "${TF_ARGS[@]}"
  exit 0
fi

terraform -chdir=infra apply "${TF_ARGS[@]}" -auto-approve

# ---------------------------------------------------------------------------
say "4/4  Done"
terraform -chdir=infra output next_steps

cat <<'EOF'

Credentials for the dashboard:
  terraform -chdir=infra output -raw api_base_url
  terraform -chdir=infra output -raw api_key

Smoke test the API right now:
  URL=$(terraform -chdir=infra output -raw api_base_url)
  KEY=$(terraform -chdir=infra output -raw api_key)
  curl -s "$URL/health" | jq
  curl -s -H "x-api-key: $KEY" "$URL/metrics" | jq '.total_calls'

EOF
