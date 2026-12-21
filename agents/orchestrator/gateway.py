"""Tool capability: reach a resolved Gateway and run a skill's authorized tools.

The Gateway is resolved from the catalog when a skill runs, so a runner only
connects to a gateway its skill actually declared. Tool names come from the skill's
`allowed-tools` contract, and the Gateway's semantic search confirms them. The
runner's tools (_platform/scoped_tools.py) are built on these functions, already
bound to the skill's Gateway.

On the scope check below: this is a **contract check, not a security boundary**.
It keeps the runner inside the intent the skill declared, and turns a drifting tool
call into a clear error instead of a silent one. Real authorization lives in IAM
and in the Gateway's own access control, which hold regardless of what the model
decides. Scale that boundary to the risk of the capability.
"""

from __future__ import annotations

import json

from _platform.errors import describe_exception
from _platform.mcp_session import call_gateway, extract_text
from _platform.registry import base_tool_name


def authorized_names(allowed_tools: list[str]) -> set[str]:
    """Both the prefixed and the unprefixed form, so either compares equal."""
    names = {name for name in allowed_tools if name}
    return names | {base_tool_name(name) for name in names}


def scope_error(tool_name: str, authorized: set[str]) -> str | None:
    """Return an error payload when a tool falls outside a skill's allowed-tools."""
    if not authorized:
        return None
    if tool_name in authorized or base_tool_name(tool_name) in authorized:
        return None
    return json.dumps(
        {
            "error": (
                f"Tool '{tool_name}' is not in the skill's allowed-tools. "
                f"Authorized: {sorted(authorized)}"
            )
        }
    )


def gateway_search(gateway_url: str, query: str) -> str:
    """Run the Gateway's semantic tool search. Errors come back as a JSON payload."""
    try:
        result = call_gateway(
            gateway_url, "gateway-search", "x_amz_bedrock_agentcore_search", {"query": query}
        )
        return extract_text(result)
    except Exception as exc:  # surfaced back to the model as a tool error
        return json.dumps({"error": f"Gateway search failed: {describe_exception(exc)}"})


def gateway_execute(gateway_url: str, tool_name: str, arguments: dict | None) -> str:
    """Call one tool on a Gateway. Errors come back as a JSON payload."""
    try:
        result = call_gateway(gateway_url, f"exec-{tool_name}", tool_name, arguments or {})
        return extract_text(result)
    except Exception as exc:
        return json.dumps(
            {"error": f"Failed to execute {tool_name}: {describe_exception(exc)}"}
        )
