"""Runtime entrypoint for the orchestrator (thin).

This file wires the pieces together and hosts the agent on AgentCore Runtime. It
stays intentionally small: the concepts live in skills.py, skill_runner.py,
delegation.py and model_policy.py. Here we build the agent, stream the run, and
emit semantic step events that a client can render.

The orchestrator runs a skill by reference through `run_skill`, which executes it
in a short-lived runner (docs/CONCEPTS.md, ADR 003). It stays on the economical
default model for the whole session and never sees a skill's instructions.

The agent is built lazily, on the first request. AgentCore Runtime requires
initialization to finish within 30 seconds, and doing credential resolution or any
network handshake at import time is enough to exceed that.
"""

from __future__ import annotations

from _platform.errors import describe_exception
from _platform.events import runner_step_in, step_from_tool_use, tool_uses_in
from _platform.request import INVOCATION_KEY, RequestContext
from bedrock_agentcore.runtime import BedrockAgentCoreApp
from config import DEFAULT_MODEL_ID
from delegation import delegate_to_agent
from model_policy import build_bedrock_model
from skill_runner import run_skill
from skills import find_agents, search_catalog
from strands import Agent
from system_prompt import ORCHESTRATOR_SYSTEM_PROMPT

ORCHESTRATOR_ROLE = "orchestrator"

# Strands adds these to every span the orchestrator emits, model calls included.
# AgentCore Observability already records each call's tokens; the role tells the
# orchestrator's calls apart from a skill runner's, which run in the same process.
TRACE_ATTRIBUTES = {"aaas.role": ORCHESTRATOR_ROLE}

app = BedrockAgentCoreApp()

_agent: Agent | None = None


def build_agent() -> Agent:
    """Build the orchestrator.

    No tool here returns a skill's instructions, so a skill cannot enter this
    agent's context. That guarantee comes from the tool set, not the prompt.
    """
    return Agent(
        name=ORCHESTRATOR_ROLE,
        model=build_bedrock_model(DEFAULT_MODEL_ID),
        system_prompt=ORCHESTRATOR_SYSTEM_PROMPT,
        callback_handler=None,
        trace_attributes=TRACE_ATTRIBUTES,
        tools=[search_catalog, find_agents, run_skill, delegate_to_agent],
    )


def get_agent() -> Agent:
    """Build the agent on first use and reuse it for later requests."""
    global _agent
    if _agent is None:
        _agent = build_agent()
    return _agent


@app.entrypoint
async def invoke(payload: dict):
    """Handle one user request and stream the response."""
    prompt = (payload or {}).get("prompt", "")
    if not prompt:
        yield {"type": "error", "message": "Missing 'prompt' in payload."}
        return

    agent = get_agent()
    request = RequestContext()

    try:
        async for event in _run(agent, prompt, request):
            yield event
    except Exception as exc:
        # A turn that fails mid-stream would otherwise render as an empty answer,
        # which reads like the agent did nothing. Surface it instead.
        yield {"type": "error", "message": f"The run failed: {describe_exception(exc)}"}

    yield {"type": "usage", **request.usage.summary()}
    yield {"type": "done"}


async def _run(agent, prompt: str, request: RequestContext):
    """Stream one run, translating agent output into client events."""
    seen: set[str] = set()
    async for event in agent.stream_async(prompt, invocation_state={INVOCATION_KEY: request}):
        request.usage.record(event, ORCHESTRATOR_ROLE, DEFAULT_MODEL_ID)

        for tool_use in tool_uses_in(event):
            if tool_use.get("toolUseId") in seen:
                continue
            seen.add(tool_use.get("toolUseId"))
            orchestrator_step = step_from_tool_use(tool_use)
            if orchestrator_step:
                yield orchestrator_step

        # Steps a skill runner reports from inside run_skill.
        runner_step = runner_step_in(event)
        if runner_step:
            yield runner_step

        if event.get("data"):
            yield {"type": "text", "data": event["data"]}


if __name__ == "__main__":
    app.run()
