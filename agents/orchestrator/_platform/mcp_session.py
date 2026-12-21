"""Session, credentials, and MCP client plumbing.

Credentials are resolved once and reused across every MCP connection (Registry
and Gateways). Gateway MCP sessions are opened lazily and cached, so repeated
tool calls do not re-authenticate or repeat the handshake. None of this is part
of the concept being taught, so it lives here rather than in the concept files.
"""

from __future__ import annotations

import atexit
import logging
import threading

import boto3
from config import AWS_REGION
from mcp_proxy_for_aws.client import aws_iam_streamablehttp_client
from strands.tools.mcp import MCPClient

# Resolved on first use, not at import. AgentCore Runtime caps initialization at
# 30 seconds, and credential resolution at import time can push past it.
_SESSION: boto3.Session | None = None

# Cache of Gateway MCP clients keyed by endpoint URL. Tools run in worker threads and
# a model may call several at once, so creation is guarded: two first calls must not
# race to open two sessions for the same Gateway.
_GATEWAY_CLIENTS: dict[str, MCPClient] = {}
_GATEWAY_LOCK = threading.Lock()

logger = logging.getLogger(__name__)

# How a call reports that the client's session is no longer running.
_SESSION_ENDED_MARKERS = ("connection to the mcp server was closed", "session is not running")


def session() -> boto3.Session:
    """Return the shared boto3 session, creating it on first use."""
    global _SESSION
    if _SESSION is None:
        _SESSION = boto3.Session(region_name=AWS_REGION)
    return _SESSION


def make_iam_mcp_client(endpoint: str, aws_service: str) -> MCPClient:
    """Build an IAM SigV4-signed MCP client for an AgentCore endpoint.

    The Registry uses the `agent-registry` signing service; Gateways stay on
    `bedrock-agentcore`. Credentials are resolved when the client connects.
    """
    return MCPClient(
        lambda: aws_iam_streamablehttp_client(
            endpoint=endpoint,
            aws_region=AWS_REGION,
            aws_service=aws_service,
            credentials=session().get_credentials(),
        )
    )


def gateway_client(gateway_url: str) -> MCPClient:
    """Return a persistent MCP client for a Gateway, opening it on first use."""
    with _GATEWAY_LOCK:
        client = _GATEWAY_CLIENTS.get(gateway_url)
        if client is None:
            client = make_iam_mcp_client(gateway_url, aws_service="bedrock-agentcore")
            client.start()
            _GATEWAY_CLIENTS[gateway_url] = client
        return client


def _drop_gateway_client(gateway_url: str) -> None:
    """Forget a Gateway client whose session has ended, so the next call reconnects."""
    with _GATEWAY_LOCK:
        client = _GATEWAY_CLIENTS.pop(gateway_url, None)
    if client is not None:
        _stop_quietly(client, gateway_url)


def _stop_quietly(client: MCPClient, gateway_url: str) -> None:
    """Stop a client whose session is already gone or the process is exiting.

    Teardown of a session that has already failed can raise from the transport, the
    event loop, or the background thread, so the exception type is not predictable.
    Swallowing it is safe: the client is already out of the cache, nothing retries
    through it, and the caller's own error (if any) is reported separately. It is
    logged at debug level so it stays visible when diagnosing.
    """
    try:
        client.stop(None, None, None)
    except Exception:
        logger.debug("Ignoring error while stopping MCP client for %s", gateway_url, exc_info=True)


def _session_ended(result: object) -> bool:
    """True when a call failed because the client's MCP session is gone."""
    status = result.get("status") if isinstance(result, dict) else getattr(result, "status", "")
    return status == "error" and any(
        marker in extract_text(result).lower() for marker in _SESSION_ENDED_MARKERS
    )


def call_gateway(gateway_url: str, tool_use_id: str, name: str, arguments: dict) -> object:
    """Call a Gateway tool over the cached session, reconnecting once if it has ended.

    A cached session does not recover by itself: one transport error after start-up
    (a timeout, a dropped connection) closes it, and every later call on that client
    fails with "Connection to the MCP server was closed". Reconnecting on that
    specific failure keeps one bad call from disabling a Gateway for the life of the
    process. Any other error is returned as-is.
    """
    for attempt in range(2):
        try:
            result = gateway_client(gateway_url).call_tool_sync(
                tool_use_id=tool_use_id, name=name, arguments=arguments
            )
        except Exception as exc:
            if attempt == 0 and any(m in str(exc).lower() for m in _SESSION_ENDED_MARKERS):
                _drop_gateway_client(gateway_url)
                continue
            raise
        if attempt == 0 and _session_ended(result):
            _drop_gateway_client(gateway_url)
            continue
        return result
    return result


def extract_text(result: object) -> str:
    """Normalize an MCP call result into text.

    The agent-registry endpoint returns content blocks as {"text": ...} without
    a "type" field, so we tolerate both dict blocks and object blocks.
    """
    if result is None:
        return ""
    if isinstance(result, dict) and "content" in result:
        for block in result["content"]:
            if isinstance(block, dict) and "text" in block:
                return block["text"]
    content = getattr(result, "content", None)
    if content:
        for block in content:
            text = getattr(block, "text", None)
            if text is not None:
                return text
            if isinstance(block, dict) and "text" in block:
                return block["text"]
    return str(result)


@atexit.register
def _close_gateway_clients() -> None:
    for gateway_url, client in list(_GATEWAY_CLIENTS.items()):
        _stop_quietly(client, gateway_url)
