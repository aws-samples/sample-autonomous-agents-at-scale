#!/usr/bin/env bash
#
# Tear down everything the sample created, in dependency order:
#   1. Catalog records and the Registry
#   2. The agents on AgentCore Runtime
#   3. The CloudFormation stack (Lambdas, Gateways, targets, IAM)
#   4. The packaging bucket
#
# Usage:
#   ./cleanup.sh
#
set -euo pipefail

STACK_NAME="${STACK_NAME:-autonomous-agents-at-scale}"
REGION="${AWS_REGION:-us-east-1}"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"

echo "This removes the sample's registry, runtimes, stack, and packaging bucket."
read -r -p "Continue? [y/N] " reply
case "$reply" in
  [yY]*) ;;
  *) echo "Aborted."; exit 0 ;;
esac

# ---- 1. Catalog -------------------------------------------------------------------

echo ""
echo ">> Removing the catalog records and the Registry..."
"$PYTHON_BIN" "$ROOT_DIR/registry/setup_registry.py" --region "$REGION" --delete || \
  echo "   (warning: registry cleanup reported an error)"

# ---- 2. Runtime agents ------------------------------------------------------------

echo ""
echo ">> Removing the AgentCore Runtime agents..."
for name in orchestrator costEstimator waReviewer; do
  # Exact name, or name plus a generated "-" suffix. A bare prefix would also
  # match, and delete, another project's runtime such as "orchestrator_mcp_server".
  # The CLI paginates and applies the query to each page, so a page without a
  # match prints "None". Keep exactly one real id.
  runtime_id="$(aws bedrock-agentcore-control list-agent-runtimes \
    --region "$REGION" \
    --query "agentRuntimes[?agentRuntimeName=='${name}' || starts_with(agentRuntimeName,'${name}-')].agentRuntimeId" \
    --output text 2>/dev/null | tr '\t' '\n' | grep -v -x -e 'None' -e '' | head -1 || true)"
  if [ -n "$runtime_id" ]; then
    aws bedrock-agentcore-control delete-agent-runtime \
      --agent-runtime-id "$runtime_id" --region "$REGION" >/dev/null 2>&1 \
      && echo "   removed: $name" \
      || echo "   (warning: could not remove $name)"
  else
    echo "   not found: $name"
  fi
done

# ---- 3. CloudFormation stack ------------------------------------------------------

echo ""
echo ">> Deleting the CloudFormation stack..."
aws cloudformation delete-stack --stack-name "$STACK_NAME" --region "$REGION"
echo "   waiting for the stack to be deleted..."
aws cloudformation wait stack-delete-complete --stack-name "$STACK_NAME" --region "$REGION" || \
  echo "   (warning: the wait timed out; check the stack in the console)"

# ---- 4. Packaging bucket ----------------------------------------------------------

ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text --region "$REGION")"
BUCKET="${STACK_NAME}-deploy-${ACCOUNT_ID}-${REGION}"
# --expected-bucket-owner: only empty and delete the bucket if this account owns
# it. `aws s3 rm` has no owner option, so the owner-checked head-bucket gates it.
if aws s3api head-bucket --bucket "$BUCKET" --region "$REGION" \
    --expected-bucket-owner "$ACCOUNT_ID" 2>/dev/null; then
  echo ""
  echo ">> Emptying and removing the packaging bucket: $BUCKET"
  aws s3 rm "s3://$BUCKET" --recursive --region "$REGION" >/dev/null
  aws s3api delete-bucket --bucket "$BUCKET" --region "$REGION" \
    --expected-bucket-owner "$ACCOUNT_ID"
fi

rm -f "$ROOT_DIR/packaged.yaml"

echo ""
echo "Cleanup complete. Verify in the console that no Gateways, runtimes, or"
echo "registry records remain before considering the account clean."
