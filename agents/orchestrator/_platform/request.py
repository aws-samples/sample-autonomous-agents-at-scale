"""State that belongs to one request, carried in the framework's invocation state.

Anything a tool needs to remember for the rest of a request lives here instead of
in module globals: the usage meter and the skill records discovery returned.
Strands hands the invocation state to every tool through its ToolContext, so two
requests never share this object.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from _platform.usage import UsageMeter

INVOCATION_KEY = "aaas_request"


@dataclass
class RequestContext:
    usage: UsageMeter = field(default_factory=UsageMeter)
    # Skill records returned by discovery in this request, keyed by record id. A skill
    # runner may only run one of these, and runs exactly the revision that was read.
    discovered_skills: dict[str, dict] = field(default_factory=dict)


def current_request(tool_context: object) -> RequestContext | None:
    """Return the request context from a tool's context, if one was provided."""
    state = getattr(tool_context, "invocation_state", None) or {}
    request = state.get(INVOCATION_KEY)
    return request if isinstance(request, RequestContext) else None
