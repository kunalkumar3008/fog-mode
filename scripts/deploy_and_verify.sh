#!/usr/bin/env bash
set -euo pipefail

# One-command AWS deployment and API smoke test for Fog Mode.
# Usage:
#   STACK_NAME=fog-mode-dev ALLOWED_ORIGIN=https://your-site.example ./scripts/deploy_and_verify.sh
#
# Defaults to EnableAlerts=false (safe public demo mode). Requires AWS CLI and SAM CLI.

STACK_NAME="${STACK_NAME:-fog-mode-dev}"
REGION="${AWS_REGION:-ap-south-1}"
ALLOWED_ORIGIN="${ALLOWED_ORIGIN:-http://localhost:8000}"

echo "==> Validating SAM template (lint)"
sam validate --lint --template template.yaml

echo "==> Building SAM application"
sam build --template template.yaml

echo "==> Deploying stack: ${STACK_NAME} (${REGION}, EnableAlerts=false)"
sam deploy \
  --stack-name "${STACK_NAME}" \
  --region "${REGION}" \
  --capabilities CAPABILITY_IAM \
  --resolve-s3 \
  --no-fail-on-empty-changeset \
  --parameter-overrides "EnableAlerts=false AllowedOrigin=${ALLOWED_ORIGIN}"

API_URL="$(aws cloudformation describe-stacks \
  --stack-name "${STACK_NAME}" \
  --region "${REGION}" \
  --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue" \
  --output text)"

if [[ -z "${API_URL}" || "${API_URL}" == "None" ]]; then
  echo "ERROR: Could not read ApiUrl output from stack ${STACK_NAME}" >&2
  exit 1
fi

echo "==> Running API smoke test against ${API_URL}"
python3 scripts/smoke_test.py "${API_URL}"

echo "==> Done. Stack=${STACK_NAME} Region=${REGION} ApiUrl=${API_URL}"
