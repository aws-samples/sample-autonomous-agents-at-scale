"""Isolated skill execution: a short-lived runner agent per skill run.

The orchestrator never loads a skill. Discovery gives it a skill's
reference and description; it chooses, and calls `run_skill` with that reference and
the task. Everything the skill needs happens here, outside the orchestrator's
context:

1. The skill record read during discovery is looked up by reference. Only a skill
   discovered in this request can run, and it runs exactly the revision that was
   read, so the model cannot invent a reference or drift to a different skill.
2. The platform resolves the skill's providers and its validated model.
3. A runner agent is built for this run only: the skill as its instructions, the
   skill's model, and tools already bound to the skill's providers. It starts with
   an empty history.
4. The runner's steps are streamed to the client as they happen. Its text is not:
   it returns a structured outcome, and the orchestrator writes the reply to the
   user, so the conversation keeps one voice.
5. The runner is discarded. The orchestrator's history keeps only the call and the
   curated outcome; the SKILL.md, the model id and the provider addresses never
   enter it.

The runner prompt (system_prompt.py) follows the collaborative-mode pattern for agent
hand-offs: say that the agent works as part of a larger task, state its task, its
context, the expected output and when it is done, and keep it inside its scope.
"""

from __future__ import annotations

import asyncio
import json
from typing import Literal

from _platform.errors import describe_exception
from _platform.events import RUNNER_SCOPE, step, step_from_tool_use, tool_uses_in
from _platform.registry import registry, skill_from_record
from _platform.request import current_request
from _platform.scoped_tools import bind_skill_tools
from model_policy import build_bedrock_model, model_for_skill
from pydantic import BaseModel, Field
from strands import Agent, ToolContext, tool
from system_prompt import SKILL_RUNNER_SYSTEM_PROMPT

RUNNER_ROLE = "runner"

# Fixed by the platform, not by the orchestrator: what a run must return and when it
# is done. Only the task and its context come from the orchestrator.
OUTPUT_SPECIFICATION = (
    "A SkillOutcome. `answer` is the complete result of the skill, following the "
    "response format the skill defines. `facts` lists every figure, identifier and "
    "date you report, each copied exactly as the providers returned it. `caveats` "
    "lists estimates, assumptions and anything you could not complete."
)
COMPLETION_CRITERIA = (
    "Every step of the skill's procedure was carried out with the providers you were "
    "given, or `status` says why it could not be."
)

RUNNER_REQUEST = """Task: {task}

Context data: {context}

Expected output: {output_specification}

Completion criterion: {completion_criteria}"""


class SkillOutcome(BaseModel):
    """What a skill run returns to the orchestrator."""

    status: Literal["completed", "partial", "not_applicable", "failed"] = Field(
        description="completed, partial (some steps failed), not_applicable, or failed"
    )
    answer: str = Field(description="The skill's result, in the format the skill defines")
    facts: list[str] = Field(
        default_factory=list, description="Figures and identifiers, copied exactly"
    )
    caveats: list[str] = Field(
        default_factory=list, description="Estimates, assumptions and gaps"
    )


def build_runner(model_id: str, skill_md: str, tools: list, skill_name: str = "") -> Agent:
    """A fresh agent for one skill run: no history, the skill's model and tools.

    Its spans carry `aaas.role=runner` and the skill's name, so AgentCore
    Observability attributes its model calls to the run rather than to the
    orchestrator that shares the process.
    """
    return Agent(
        name="skill-runner",
        model=build_bedrock_model(model_id),
        system_prompt=SKILL_RUNNER_SYSTEM_PROMPT + skill_md,
        tools=tools,
        callback_handler=None,
        trace_attributes={
            "aaas.role": RUNNER_ROLE,
            "aaas.skill": skill_name,
        },
    )


def _resolve_providers(skill) -> tuple:
    """Resolve the skill's Gateway and the peers it names from the catalog."""
    reg = registry()
    gateway = reg.resolve_tools(skill.allowed_tools, skill.scope)
    peers = {}
    for name in skill.agents:
        binding = reg.find_agent(name)
        if binding:
            peers[name] = binding
    return gateway, peers


def _outcome(status: str, answer: str, caveats: list[str] | None = None) -> str:
    return SkillOutcome(status=status, answer=answer, caveats=caveats or []).model_dump_json()


@tool(context=True)
async def run_skill(skill_ref: str, task: str, context: str, tool_context: ToolContext):
    """Run a skill from the catalog in an isolated runner and return its outcome.

    Call this when discovery finds a skill describing the objective. You do not
    need, and will not see, the skill's instructions: pass its reference and the
    task. The outcome comes back as JSON with `status`, `answer`, `facts` and
    `caveats`.

    Args:
        skill_ref: The skill's `ref`, exactly as search_catalog returned it.
        task: The user's request, stated completely and faithfully, including every
            period, filter, region or constraint the user gave.
        context: What this run needs from the conversation so far: relevant
            findings, figures, risks, caveats and user constraints, each stated
            briefly and with its source. The runner has no other view of the
            conversation. Write "none: <reason>" only on the first turn or when
            nothing earlier bears on the task.
    """
    request = current_request(tool_context)
    record = request.discovered_skills.get(skill_ref) if request else None
    if record is None:
        yield _outcome(
            "failed",
            f"'{skill_ref}' is not a skill discovered in this request. "
            "Call search_catalog and use a `ref` it returns.",
        )
        return

    skill = skill_from_record(record)
    model_id = model_for_skill(skill.model)
    yield step("skill_run_started", skill=skill.name)

    try:
        # Catalog lookups block on network I/O; keep them off the event loop.
        gateway, peers = await asyncio.to_thread(_resolve_providers, skill)
        runner = build_runner(
            model_id, skill.instructions, bind_skill_tools(gateway, peers), skill.name
        )
    except Exception as exc:
        yield step("skill_run_completed", skill=skill.name, status="failed")
        yield _outcome("failed", f"Could not prepare the skill: {describe_exception(exc)}")
        return

    yield step("model_selected", model=model_id, scope=RUNNER_SCOPE, skill_name=skill.name)

    prompt = RUNNER_REQUEST.format(
        task=task,
        # Passed exactly as the orchestrator wrote it: choosing the context is its call.
        context=context,
        output_specification=OUTPUT_SPECIFICATION,
        completion_criteria=COMPLETION_CRITERIA,
    )
    gateway_url = gateway.gateway_url if gateway else ""
    seen: set[str] = set()
    outcome: SkillOutcome | None = None

    try:
        async for event in runner.stream_async(prompt, structured_output_model=SkillOutcome):
            request.usage.record(event, RUNNER_ROLE, model_id)
            for tool_use in tool_uses_in(event):
                if tool_use.get("toolUseId") in seen:
                    continue
                seen.add(tool_use.get("toolUseId"))
                runner_step = step_from_tool_use(
                    tool_use, scope=RUNNER_SCOPE, skill_name=skill.name, gateway_url=gateway_url
                )
                if runner_step:
                    yield runner_step
            result = event.get("result") if isinstance(event, dict) else None
            if result is not None and getattr(result, "structured_output", None) is not None:
                outcome = result.structured_output
    except Exception as exc:
        yield step("skill_run_completed", skill=skill.name, status="failed")
        yield _outcome("failed", f"The skill run failed: {describe_exception(exc)}")
        return

    if outcome is None:
        yield step("skill_run_completed", skill=skill.name, status="failed")
        yield _outcome("failed", "The skill run ended without an outcome.")
        return

    yield step("skill_run_completed", skill=skill.name, status=outcome.status)
    # The last value yielded is the tool's result, the only thing the orchestrator keeps.
    yield json.dumps(outcome.model_dump(), ensure_ascii=False)
