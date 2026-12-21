"""Well-Architected reviewer specialist, served as an A2A server on AgentCore Runtime.

A self-contained reasoning specialist: it receives an architecture description in
the A2A message and returns a pillar-by-pillar review. It declares an economical
model, since this task is lighter reasoning than cost estimation, which shows the
per-capability model economy applied to a peer agent.

NOTE: validate the A2AServer wiring against your runtime version; this follows the
documented Strands A2A server shape (0.0.0.0:9000, agent card at /.well-known).
"""

from __future__ import annotations

import os

from a2a_runtime import A2A_PORT, serve
from strands import Agent
from strands.models import BedrockModel
from strands.multiagent.a2a import A2AServer
from system_prompt import WELL_ARCHITECTED_REVIEWER_SYSTEM_PROMPT

# An economical model: this review is lighter reasoning.
MODEL_ID = os.environ.get(
    "WA_REVIEWER_MODEL_ID", "global.anthropic.claude-haiku-4-5-20251001-v1:0"
)

# Optional Amazon Bedrock Guardrail, off when GUARDRAIL_ID is empty (see the
# orchestrator's model_policy.py for what it does and does not cover).
_GUARDRAIL_ID = os.environ.get("GUARDRAIL_ID", "").strip()
_GUARDRAIL = (
    {
        "guardrail_id": _GUARDRAIL_ID,
        "guardrail_version": os.environ.get("GUARDRAIL_VERSION", "DRAFT").strip(),
        "guardrail_redact_output": True,
    }
    if _GUARDRAIL_ID
    else {}
)

_agent = Agent(
    model=BedrockModel(model_id=MODEL_ID, **_GUARDRAIL),
    system_prompt=WELL_ARCHITECTED_REVIEWER_SYSTEM_PROMPT,
    name="well-architected-reviewer",
    description="Reviews an AWS architecture against the Well-Architected pillars.",
)

# Bind to all interfaces: the A2A server runs inside an AgentCore Runtime container,
# and the platform reaches it through the container network, not the public internet.
# Access is controlled by IAM on the runtime, not by the bind address.
app = A2AServer(_agent, host="0.0.0.0", port=A2A_PORT)  # nosec B104

if __name__ == "__main__":
    # serve() adds the GET /ping the runtime health check needs (see a2a_runtime.py).
    serve(app)
