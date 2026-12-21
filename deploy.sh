#!/usr/bin/env bash
#
# Deploy the sample in four stages, ordered by dependency:
#   1. Tool infrastructure via CloudFormation (Lambdas, 2 Gateways, targets, IAM)
#   2. The two A2A specialists on AgentCore Runtime (they need nothing from the
#      catalog, so they come first and their ARNs become catalog records)
#   3. The governed catalog (SKILL, MCP and AGENT records), which yields REGISTRY_ID
#   4. The orchestrator, which needs REGISTRY_ID to reach the catalog at runtime
#
# Agents are deployed with direct code deployment (a zip on S3), so Docker is not
# required. See infrastructure/deploy_runtimes.py.
#
# Usage:
#   ./deploy.sh
#
# Environment overrides:
#   STACK_NAME  (default: autonomous-agents-at-scale)
#   AWS_REGION  (default: us-east-1)
#   PYTHON_BIN  (default: python3) must have boto3
#   GUARDRAIL_ID       (optional) Amazon Bedrock Guardrail applied to every agent
#   GUARDRAIL_VERSION  (default: DRAFT) pin a numbered version in production
#
set -euo pipefail

STACK_NAME="${STACK_NAME:-autonomous-agents-at-scale}"
REGION="${AWS_REGION:-us-east-1}"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Both the catalog and the runtime deployment steps need a Python with boto3.
# Override with PYTHON_BIN if your interpreter lives in a virtual environment.
PYTHON_BIN="${PYTHON_BIN:-python3}"
GUARDRAIL_ID="${GUARDRAIL_ID:-}"
GUARDRAIL_VERSION="${GUARDRAIL_VERSION:-DRAFT}"
GUARDRAIL_ARGS=()
if [ -n "$GUARDRAIL_ID" ]; then
  GUARDRAIL_ARGS=(--guardrail-id "$GUARDRAIL_ID" --guardrail-version "$GUARDRAIL_VERSION")
fi
if ! "$PYTHON_BIN" -c "import boto3" >/dev/null 2>&1; then
  echo "ERROR: '$PYTHON_BIN' cannot import boto3." >&2
  echo "       Install it, or point PYTHON_BIN at an interpreter that has it:" >&2
  echo "       PYTHON_BIN=/path/to/venv/bin/python ./deploy.sh" >&2
  exit 1
fi

echo "=================================================="
echo "  Autonomous Agents at Scale - deploy"
echo "  Stack:  $STACK_NAME"
echo "  Region: $REGION"
if [ -n "$GUARDRAIL_ID" ]; then
  echo "  Guardrail: $GUARDRAIL_ID (version $GUARDRAIL_VERSION)"
else
  echo "  Guardrail: none"
fi
echo "=================================================="

stack_output() {
  aws cloudformation describe-stacks \
    --stack-name "$STACK_NAME" --region "$REGION" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue | [0]" \
    --output text
}

# ---- 1. Tool infrastructure -------------------------------------------------------

ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text --region "$REGION")"
BUCKET="${STACK_NAME}-deploy-${ACCOUNT_ID}-${REGION}"

if ! aws s3api head-bucket --bucket "$BUCKET" --region "$REGION" \
    --expected-bucket-owner "$ACCOUNT_ID" 2>/dev/null; then
  echo ""
  echo ">> Creating the packaging bucket: $BUCKET"
  if [ "$REGION" = "us-east-1" ]; then
    aws s3api create-bucket --bucket "$BUCKET" --region "$REGION"
  else
    aws s3api create-bucket --bucket "$BUCKET" --region "$REGION" \
      --create-bucket-configuration LocationConstraint="$REGION"
  fi
fi
# Packaging and the runtime upload write code to this bucket. Confirm this account
# owns it before writing, so a same-named bucket in another account is never used.
# (CreateBucket has no owner parameter; it fails if the name is taken.)
aws s3api head-bucket --bucket "$BUCKET" --region "$REGION" \
  --expected-bucket-owner "$ACCOUNT_ID" >/dev/null

echo ""
echo ">> Packaging the CloudFormation template..."
aws cloudformation package \
  --template-file "$ROOT_DIR/infrastructure/template.yaml" \
  --s3-bucket "$BUCKET" \
  --output-template-file "$ROOT_DIR/packaged.yaml" \
  --region "$REGION"

echo ""
echo ">> Deploying the tool infrastructure..."
aws cloudformation deploy \
  --template-file "$ROOT_DIR/packaged.yaml" \
  --stack-name "$STACK_NAME" \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides "GuardrailId=$GUARDRAIL_ID" \
  --region "$REGION"

RUNTIME_ROLE_ARN="$(stack_output AgentRuntimeRoleArn)"
GATEWAY_ROLE_ARN="$(stack_output GatewayRoleArn)"

# ---- 2. A2A specialists -----------------------------------------------------------

echo ""
echo ">> Deploying the A2A specialists to AgentCore Runtime..."
"$PYTHON_BIN" "$ROOT_DIR/infrastructure/deploy_runtimes.py" \
  --bucket "$BUCKET" \
  --role-arn "$RUNTIME_ROLE_ARN" \
  --region "$REGION" \
  --only costEstimator \
  ${GUARDRAIL_ARGS[@]+"${GUARDRAIL_ARGS[@]}"}
"$PYTHON_BIN" "$ROOT_DIR/infrastructure/deploy_runtimes.py" \
  --bucket "$BUCKET" \
  --role-arn "$RUNTIME_ROLE_ARN" \
  --region "$REGION" \
  --only waReviewer \
  ${GUARDRAIL_ARGS[@]+"${GUARDRAIL_ARGS[@]}"}

# Match the exact name, or the name followed by "-" (a generated suffix), the same
# rule as find_runtime() in deploy_runtimes.py. A bare prefix match is not enough:
# "orchestrator" also matches another project's "orchestrator_mcp_server".
# Return exactly one ARN and nothing else: a stray line or the literal "None" would
# be published into an agent card and only surface later as a delegation failure.
runtime_arn() {
  aws bedrock-agentcore-control list-agent-runtimes --region "$REGION" \
    --query "agentRuntimes[?agentRuntimeName=='$1' || starts_with(agentRuntimeName,'$1-')].agentRuntimeArn" \
    --output text 2>/dev/null | tr '\t' '\n' | grep '^arn:' | head -1
}
COST_ESTIMATOR_ARN="$(runtime_arn costEstimator)"
WA_REVIEWER_ARN="$(runtime_arn waReviewer)"

# ---- 3. Governed catalog ----------------------------------------------------------

echo ""
echo ">> Publishing the catalog records (Registry)..."
"$PYTHON_BIN" "$ROOT_DIR/registry/setup_registry.py" \
  --stack-name "$STACK_NAME" \
  --region "$REGION" \
  --gateway-role-arn "$GATEWAY_ROLE_ARN" \
  --cost-estimator-endpoint "${COST_ESTIMATOR_ARN:-}" \
  --wa-reviewer-endpoint "${WA_REVIEWER_ARN:-}" \
  | tee "$ROOT_DIR/.deploy-registry.log"

REGISTRY_ID="$(grep -oE 'REGISTRY_ID = [A-Za-z0-9_-]+' "$ROOT_DIR/.deploy-registry.log" \
  | tail -1 | awk '{print $3}')"
rm -f "$ROOT_DIR/.deploy-registry.log"

if [ -z "$REGISTRY_ID" ]; then
  echo "ERROR: could not determine REGISTRY_ID from the catalog step." >&2
  exit 1
fi

# ---- 4. Orchestrator --------------------------------------------------------------

echo ""
echo ">> Deploying the orchestrator to AgentCore Runtime..."
"$PYTHON_BIN" "$ROOT_DIR/infrastructure/deploy_runtimes.py" \
  --bucket "$BUCKET" \
  --role-arn "$RUNTIME_ROLE_ARN" \
  --region "$REGION" \
  --registry-id "$REGISTRY_ID" \
  --only orchestrator \
  ${GUARDRAIL_ARGS[@]+"${GUARDRAIL_ARGS[@]}"}

ORCHESTRATOR_ARN="$(runtime_arn orchestrator)"

echo ""
echo "=================================================="
echo "  DEPLOY COMPLETE"
echo "  REGISTRY_ID        = $REGISTRY_ID"
echo "  ORCHESTRATOR ARN   = $ORCHESTRATOR_ARN"
echo ""
echo "  Run the demo client with:"
echo "    export AGENT_RUNTIME_ARN=$ORCHESTRATOR_ARN"
echo "    $PYTHON_BIN frontend/server.py"
echo ""
echo "  Publish the team skill live with:"
echo "    $PYTHON_BIN registry/setup_registry.py --publish-team --region $REGION"
echo "=================================================="
