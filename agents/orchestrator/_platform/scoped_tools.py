"""Tools bound to one skill's resolved providers, for a skill runner.

A runner never sees a Gateway URL or a peer endpoint. Its tools are built already
pointing at the providers the catalog resolved for the skill, and they refuse
anything outside the skill's contract. Because the binding lives in each runner's
own tools rather than in module state, two runners never share a scope.

The tool names are the ones the SKILL.md procedures use (`search_gateway`,
`execute_gateway_tool`, `delegate_to_agent`). No argument carries a provider
address, and a peer is named by its catalog name.

The allowed-tools check is a contract check, not a security boundary.
Authorization stays in IAM and in the Gateway (docs/CONCEPTS.md, ADR 001).
"""

from __future__ import annotations

import json

from delegation import send_to_peer
from gateway import authorized_names, gateway_execute, gateway_search, scope_error
from strands import tool

from _platform.registry import AgentBinding, GatewayScope


def bind_skill_tools(
    gateway: GatewayScope | None, peers: dict[str, AgentBinding]
) -> list:
    """Build the runner's tools for exactly the providers its skill resolved.

    Args:
        gateway: The Gateway and allowed tools the skill resolved to, if any.
        peers: Peers the skill orchestrates, keyed by the name the skill uses.
    """
    tools: list = []

    if gateway is not None:
        authorized = authorized_names(gateway.allowed_tools)

        @tool
        def search_gateway(query: str) -> str:
            """Search this skill's Gateway for tools by semantics.

            Args:
                query: Natural-language description of the tool needed.
            """
            return gateway_search(gateway.gateway_url, query)

        @tool
        def execute_gateway_tool(tool_name: str, arguments: dict | None = None) -> str:
            """Execute one of this skill's tools on its Gateway.

            Args:
                tool_name: Full tool name as listed in the skill's allowed-tools,
                    including the target prefix (for example,
                    finops___get_cost_breakdown).
                arguments: Tool arguments.
            """
            out_of_scope = scope_error(tool_name, authorized)
            if out_of_scope:
                return out_of_scope
            return gateway_execute(gateway.gateway_url, tool_name, arguments)

        tools += [search_gateway, execute_gateway_tool]

    if peers:

        @tool
        def delegate_to_agent(agent_name: str, message: str) -> str:
            """Delegate a sub-task to one of this skill's peer agents over A2A.

            Args:
                agent_name: The peer's name as the skill refers to it.
                message: A clear, self-contained task description. The peer has no
                    access to this task's context, so include everything it needs.
            """
            peer = peers.get(agent_name)
            if peer is None:
                return json.dumps(
                    {
                        "error": (
                            f"'{agent_name}' is not a peer of this skill. "
                            f"Available: {sorted(peers)}"
                        )
                    }
                )
            return send_to_peer(peer.endpoint, message)

        tools.append(delegate_to_agent)

    return tools
