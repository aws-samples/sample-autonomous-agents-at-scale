"""Agent capability: delegate a sub-task to a specialist peer over A2A.

Specialist agents are first-class catalog records (their agent card lives in the
Registry). Discovery returns a specialist's address with its card; this tool
delegates a task to it. A skill runner reaches the peers its skill names through
`send_to_peer`, already bound to their addresses (_platform/scoped_tools.py).

This module is deliberately NOT named `a2a`. Direct code deployment flattens the
agent's files into the same directory as its dependencies, so a module named
`a2a.py` is shadowed by the `a2a` package that `strands-agents[a2a]` installs, and
the runtime fails to start with an ImportError.

Peers hosted on AgentCore Runtime are addressed by their runtime ARN and reached
through InvokeAgentRuntime, which handles SigV4 and session isolation. AgentCore
passes the A2A JSON-RPC payload through to the peer's container unchanged, so we
send a standard `message/send` request.
"""

from __future__ import annotations

import json
import uuid

from _platform.mcp_session import session
from strands import tool


def _a2a_message_send(text: str) -> bytes:
    """Build a standard A2A `message/send` JSON-RPC request."""
    return json.dumps(
        {
            "jsonrpc": "2.0",
            "id": str(uuid.uuid4()),
            "method": "message/send",
            "params": {
                "message": {
                    "role": "user",
                    "parts": [{"kind": "text", "text": text}],
                    "messageId": str(uuid.uuid4()),
                }
            },
        }
    ).encode("utf-8")


def _text_from_a2a_response(payload: object) -> str:
    """Pull the readable text out of an A2A result.

    A reply may arrive as a message with parts, or as a task carrying artifacts.
    Both shapes are handled here so the concept stays readable at the call site.
    """
    if isinstance(payload, str):
        return payload
    if not isinstance(payload, dict):
        return str(payload)

    result = payload.get("result", payload)
    chunks: list[str] = []

    def collect(parts: object) -> None:
        if isinstance(parts, list):
            for part in parts:
                if isinstance(part, dict) and part.get("text"):
                    chunks.append(str(part["text"]))

    collect(result.get("parts"))
    for artifact in result.get("artifacts") or []:
        if isinstance(artifact, dict):
            collect(artifact.get("parts"))
    history = result.get("status", {}).get("message") if isinstance(result, dict) else None
    if isinstance(history, dict):
        collect(history.get("parts"))

    return "\n".join(chunks) if chunks else json.dumps(result, ensure_ascii=False)


@tool
def delegate_to_agent(agent_endpoint: str, message: str) -> str:
    """Delegate a sub-task to a specialist agent over A2A.

    Args:
        agent_endpoint: The peer's `endpoint`, exactly as search_catalog or
            find_agents returned it. For peers on AgentCore Runtime this is the
            runtime ARN.
        message: A clear, self-contained task description. The specialist has no
            access to this conversation, so include everything it needs.
    """
    return send_to_peer(agent_endpoint, message)


def send_to_peer(agent_endpoint: str, message: str) -> str:
    """Send one A2A `message/send` to a peer and return its readable reply."""
    if not agent_endpoint:
        return json.dumps({"error": "No agent endpoint was given."})

    try:
        client = session().client("bedrock-agentcore")
        response = client.invoke_agent_runtime(
            agentRuntimeArn=agent_endpoint,
            runtimeSessionId=str(uuid.uuid4()),
            payload=_a2a_message_send(message),
        )
        raw = response["response"].read()
        text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        try:
            return _text_from_a2a_response(json.loads(text))
        except json.JSONDecodeError:
            return text
    except Exception as exc:  # surfaced to the model as a tool error
        return json.dumps({"error": f"A2A delegation failed: {exc}"})
