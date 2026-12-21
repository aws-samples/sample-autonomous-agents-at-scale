#!/usr/bin/env bash
#
# Run the orchestrator locally against the deployed Registry and Gateways.
#
# This is the fast development loop: the same agent code that runs on AgentCore
# Runtime is served locally, so you can iterate on the concept files without a
# redeploy. The catalog, the Gateways, and the specialist agents stay in AWS.
#
# Usage:
#   export REGISTRY_ID=<from the deploy output>
#   ./dev-local.sh
#
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REGION="${AWS_REGION:-us-east-1}"

if [ -z "${REGISTRY_ID:-}" ]; then
  echo "ERROR: set REGISTRY_ID first (printed by ./deploy.sh)." >&2
  exit 1
fi

export AWS_REGION="$REGION"
export REGISTRY_ID

echo "Registry: $REGISTRY_ID"
echo "Region:   $REGION"
echo "Serving the orchestrator locally on http://127.0.0.1:8080"
echo "Invoke it with:"
echo "  curl -N -X POST http://127.0.0.1:8080/invocations \\"
echo "       -H 'Content-Type: application/json' \\"
echo "       -d '{\"prompt\":\"What did we spend last month?\"}'"
echo ""

cd "$ROOT_DIR/agents/orchestrator"
exec python3 agent.py
