"""Catalog discovery: skills by reference, peer agents by their cards.

Two ways to reach a capability, and the catalog serves both (see ADR 002):

- **A peer agent, discovered directly.** `find_agents` queries the catalog and
  returns agent cards, including where to reach each peer. A card already states
  what the agent does, so plain delegation needs no skill record.
- **A skill, run by reference.** A skill is worth having when there is a procedure
  to govern: an order of steps, business rules, a response format, and the model
  validated for the task. A skill may orchestrate tools, peer agents, or both.
  Discovery hands the orchestrator only a skill's reference and description; the
  skill itself runs in an isolated runner (skill_runner.py).
"""

from __future__ import annotations

import json

from _platform.errors import describe_exception
from _platform.registry import record_ref, registry
from _platform.request import current_request
from strands import ToolContext, tool


@tool(context=True)
def search_catalog(
    query: str, record_type: str = "", tool_context: ToolContext | None = None
) -> str:
    """Search the governed catalog for a capability.

    By default this returns both the skills and the peer agents that match, so the
    two options can be compared in one step. Searching only skills first tends to
    lead to running a skill that merely shares a topic with the request.

    Args:
        query: Natural-language description of what you need to do.
        record_type: Leave empty to search both. Use SKILL, AGENT or MCP to narrow.
    """
    kind = (record_type or "").upper()
    if kind == "AGENT":
        return find_agents(query)

    reg = registry()
    result: dict[str, object] = {}
    # A skill is named by reference, never loaded here. The record read now is kept
    # for this request, so the runner executes exactly the skill the model chose
    # from its description.
    request = current_request(tool_context)

    try:
        records = reg.search(query, record_type=kind or "SKILL")
        entries = []
        for record in records:
            # Only what the model needs in order to choose: identity and purpose.
            entry = {
                "name": record.get("name", ""),
                "recordType": record.get("recordType", kind or "SKILL"),
                "description": record.get("description", ""),
            }
            ref = record_ref(record)
            if request is not None and entry["recordType"] == "SKILL" and ref:
                request.discovered_skills[ref] = record
                entry = {"ref": ref, **entry}
            entries.append(entry)
        result["skills" if not kind or kind == "SKILL" else "records"] = entries
    except Exception as exc:
        return json.dumps({"error": f"Catalog search failed: {describe_exception(exc)}"})

    # Peers are shown alongside skills, with their endpoints, so delegation needs no
    # second discovery round and no skill record.
    if not kind:
        try:
            result["agents"] = [
                {
                    "name": b.name,
                    "description": b.description,
                    "skills": b.skills,
                    "endpoint": b.endpoint,
                }
                for b in reg.discover_agents(query)
            ]
        except Exception as exc:
            result["agentsError"] = describe_exception(exc)

    return json.dumps(result, ensure_ascii=False)


@tool
def find_agents(query: str) -> str:
    """Find peer agents in the catalog that can take on a task.

    Returns each peer's advertised skills and the endpoint to reach it, so you can
    call `delegate_to_agent` directly. No skill is required to delegate.

    Args:
        query: Natural-language description of the task to delegate.
    """
    try:
        bindings = registry().discover_agents(query)
    except Exception as exc:
        return json.dumps({"error": f"Agent discovery failed: {describe_exception(exc)}"})

    if not bindings:
        return json.dumps({"agents": [], "note": "No peer agent matches that task."})

    return json.dumps(
        {
            "agents": [
                {
                    "name": b.name,
                    "description": b.description,
                    "skills": b.skills,
                    "endpoint": b.endpoint,
                }
                for b in bindings
            ]
        },
        ensure_ascii=False,
    )
