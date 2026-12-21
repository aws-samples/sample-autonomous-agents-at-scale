"""Environment-driven configuration for the orchestrator.

No environment-specific values are hardcoded. The registry id and profile come
from the environment; region and model ids have public, non-secret defaults.
"""

import os

AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")

# AgentCore Registry (required at runtime; resolved from the deploy output).
REGISTRY_ID = os.environ.get("REGISTRY_ID", "")

# AWS Agent Registry namespace endpoint (data plane / MCP).
REGISTRY_ENDPOINT = (
    f"https://agent-registry.{AWS_REGION}.api.aws/registry/{REGISTRY_ID}/mcp"
    if REGISTRY_ID
    else ""
)

# The orchestrator's economical model, for the whole session. A skill runs on the
# model it declares as validated, in its own runner (see model_policy.py).
DEFAULT_MODEL_ID = os.environ.get("DEFAULT_MODEL_ID", "global.anthropic.claude-haiku-5-5")

# Output ceiling per model call. It is a safety cap, not a target: a call is billed
# for the tokens it generates, so headroom costs nothing, while a truncated
# structured outcome fails the whole skill run. Every model the sample uses accepts
# this value. Bedrock reserves max_tokens against the tokens-per-minute quota when a
# call starts, so a much larger value lowers concurrency under load.
MAX_OUTPUT_TOKENS = int(os.environ.get("MAX_OUTPUT_TOKENS", "16384"))

# Optional Amazon Bedrock Guardrail, applied to every model call the orchestrator
# and its skill runners make. Off when GUARDRAIL_ID is empty. Pin a numbered
# version in production; DRAFT changes whenever the guardrail is edited.
GUARDRAIL_ID = os.environ.get("GUARDRAIL_ID", "").strip()
GUARDRAIL_VERSION = os.environ.get("GUARDRAIL_VERSION", "DRAFT").strip()
