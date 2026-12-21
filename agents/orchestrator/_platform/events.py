"""Semantic step events: the contract between the agents and any client.

Agents emit meaning (which capability, which provider); presentation choices such as
labels and icons belong to the client. The orchestrator and the skill runner share
this one mapping, so a step reads the same wherever it happens. Steps taken inside a
skill runner carry `scope: "skill"` and the skill's name (`skillName`), so a client
can show them as part of that skill.
"""

from __future__ import annotations

# Every step event an agent can emit. The UI keeps one label per entry; a unit test
# holds the two in step.
STEP_EVENTS = (
    "catalog_search",
    "agent_discovery",
    "skill_run_started",
    "skill_run_completed",
    "model_selected",
    "gateway_search",
    "tool_executed",
    "delegated",
)

RUNNER_SCOPE = "skill"


def step(event: str, *, scope: str | None = None, skill_name: str | None = None, **fields) -> dict:
    """Build a step event, tagging it with the runner scope when given."""
    payload = {"type": "step", "event": event, **fields}
    if scope:
        payload["scope"] = scope
        if skill_name:
            payload["skillName"] = skill_name
    return payload


def step_from_tool_use(
    tool_use: dict,
    *,
    scope: str | None = None,
    skill_name: str | None = None,
    gateway_url: str = "",
) -> dict | None:
    """Map a tool call to a semantic step event, or None if it has no meaning to show.

    A skill runner's tools are already bound to their gateway and peers, so their
    inputs carry no URL or endpoint. The caller passes the bound gateway URL, and a
    runner's peer is identified by its catalog name. The orchestrator's own
    delegations name the peer by endpoint.
    """
    name = tool_use.get("name")
    inp = tool_use.get("input") or {}
    tag = {"scope": scope, "skill_name": skill_name}

    if name == "search_catalog":
        return step(
            "catalog_search",
            recordType=inp.get("record_type", "SKILL"),
            query=inp.get("query", ""),
            **tag,
        )
    if name == "find_agents":
        return step("agent_discovery", query=inp.get("query", ""), **tag)
    # run_skill reports its own start and end from inside the tool, where the skill's
    # name is known, so its call has no step of its own here.
    if name == "search_gateway":
        return step(
            "gateway_search",
            gateway_url=gateway_url,
            query=inp.get("query", ""),
            **tag,
        )
    if name == "execute_gateway_tool":
        return step("tool_executed", tool=inp.get("tool_name", ""), **tag)
    if name == "delegate_to_agent":
        return step(
            "delegated", agent=inp.get("agent_endpoint") or inp.get("agent_name", ""), **tag
        )
    return None


def tool_uses_in(event: dict) -> list[dict]:
    """Tool calls carried by a completed assistant message in a stream event."""
    message = event.get("message") if isinstance(event, dict) else None
    if not message or message.get("role") != "assistant":
        return []
    return [
        block["toolUse"]
        for block in message.get("content") or []
        if isinstance(block, dict) and isinstance(block.get("toolUse"), dict)
    ]


def runner_step_in(event: dict) -> dict | None:
    """A step a skill runner reported from inside its tool call, if this is one.

    `run_skill` streams its runner's steps as tool stream events. Only step payloads
    are forwarded to the client; the runner's own text never is, because the answer
    to the user is the orchestrator's.
    """
    stream = event.get("tool_stream_event") if isinstance(event, dict) else None
    data = stream.get("data") if isinstance(stream, dict) else None
    if isinstance(data, dict) and data.get("type") == "step":
        return data
    return None
