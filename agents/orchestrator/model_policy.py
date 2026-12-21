"""Per-capability model selection: the platform, not the LLM, chooses the model.

This is where the economy of the sample lives. The orchestrator runs on an
economical default model for the whole session: discovery, delegation and writing
the reply. A skill runs in its own runner, built on the model the skill declares as
validated. Keeping this in one small, readable place is deliberate: the cost story
should be understandable at a glance, not spread across the codebase.
"""

from __future__ import annotations

from _platform.mcp_session import session
from config import DEFAULT_MODEL_ID, GUARDRAIL_ID, GUARDRAIL_VERSION, MAX_OUTPUT_TOKENS
from strands.models import BedrockModel


def guardrail_settings() -> dict:
    """BedrockModel arguments for the optional Bedrock Guardrail, or {} when off.

    The guardrail evaluates the whole conversation sent to the model, including
    tool and peer results, and the model's output. It adds a content filter and a
    prompt-attack filter in front of the model; it does not replace the IAM and
    Gateway scoping that limit what the agent can call.
    """
    if not GUARDRAIL_ID:
        return {}
    return {
        "guardrail_id": GUARDRAIL_ID,
        "guardrail_version": GUARDRAIL_VERSION,
        "guardrail_redact_output": True,
    }


def build_bedrock_model(model_id: str) -> BedrockModel:
    """Create a BedrockModel reusing the shared session and credentials.

    The output limit is set explicitly. Left to each model's default, a model can
    stop mid-answer on a long reply (about 1,000 tokens), and the turn fails with
    MaxTokensReachedException.
    """
    return BedrockModel(
        model_id=model_id,
        boto_session=session(),
        max_tokens=MAX_OUTPUT_TOKENS,
        **guardrail_settings(),
    )


def model_for_skill(skill_model_id: str) -> str:
    """The model a skill runner is built with: the skill's validated model.

    A runner is born on its model and dies with it, so no agent ever switches model
    mid-conversation and no history has to stay portable between models. A skill
    that declares no model runs on the economical default.
    """
    return (skill_model_id or "").strip() or DEFAULT_MODEL_ID
