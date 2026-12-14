#!/usr/bin/env bash
# Delete everything this project created. Run it the moment you are done
# demoing - with a fixed credit balance, an idle stack is still a leaking one
# (S3 storage, DynamoDB PITR backups, log retention).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

REGION="${AWS_REGION:-us-east-1}"

echo "This destroys the CallInsight stack in ${REGION}, including all"
echo "recordings, transcripts, summaries and dashboard data."
read -r -p "Type 'destroy' to confirm: " CONFIRM
[ "$CONFIRM" = "destroy" ] || { echo "Aborted."; exit 1; }

BUCKET=$(terraform -chdir=infra output -raw data_bucket 2>/dev/null || true)

if [ -n "${BUCKET:-}" ]; then
  echo "Emptying s3://${BUCKET} (versioned, so delete markers too)..."
  aws s3 rm "s3://${BUCKET}" --recursive --region "$REGION" >/dev/null 2>&1 || true
  # Versioned buckets need the versions removing explicitly or the bucket
  # delete fails. force_destroy handles this too, but doing it here keeps the
  # terraform destroy fast and predictable.
  aws s3api list-object-versions --bucket "$BUCKET" --region "$REGION" \
    --output json --query '{Objects: Versions[].{Key:Key,VersionId:VersionId}}' 2>/dev/null \
    | jq -c '. | select(.Objects != null)' \
    | while read -r batch; do
        aws s3api delete-objects --bucket "$BUCKET" --region "$REGION" \
          --delete "$batch" >/dev/null 2>&1 || true
      done
  aws s3api list-object-versions --bucket "$BUCKET" --region "$REGION" \
    --output json --query '{Objects: DeleteMarkers[].{Key:Key,VersionId:VersionId}}' 2>/dev/null \
    | jq -c '. | select(.Objects != null)' \
    | while read -r batch; do
        aws s3api delete-objects --bucket "$BUCKET" --region "$REGION" \
          --delete "$batch" >/dev/null 2>&1 || true
      done
fi

echo "Cleaning up Transcribe jobs (they are not Terraform-managed)..."
aws transcribe list-transcription-jobs --region "$REGION" --max-results 100 \
  --query 'TranscriptionJobSummaries[].TranscriptionJobName' --output text 2>/dev/null \
  | tr '\t' '\n' | while read -r J; do
      [ -n "$J" ] && aws transcribe delete-transcription-job \
        --transcription-job-name "$J" --region "$REGION" >/dev/null 2>&1 || true
    done

terraform -chdir=infra destroy -input=false -auto-approve -var "aws_region=${REGION}"

echo
echo "Gone. Confirm there is nothing left billing you:"
echo "  https://${REGION}.console.aws.amazon.com/cost-management/home#/cost-explorer"
