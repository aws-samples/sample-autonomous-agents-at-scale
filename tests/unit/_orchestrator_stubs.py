"""Shared stubs for importing orchestrator modules without their runtime packages.

The orchestrator imports Strands, boto3 and the MCP proxy at load time. These tests
do not need them, so leaf external packages are replaced in ``sys.modules`` through
monkeypatch (removed after each test). The real ``_platform`` package and the
concept files load from disk, so the code under test is the shipped code.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ORCHESTRATOR = ROOT / "agents" / "orchestrator"

DEFAULT_MODEL = "default-model"

# Orchestrator modules re-imported against the stubs in every test.
_OWN_MODULES = (
    "agent", "config", "delegation", "gateway", "model_policy", "skill_runner", "skills",
    "system_prompt", "_platform.events", "_platform.mcp_session", "_platform.registry",
    "_platform.request", "_platform.scoped_tools", "_platform.usage",
)


class ToolContext:
    """Stand-in for strands.ToolContext."""

    def __init__(self, invocation_state=None, agent=None):
        self.invocation_state = invocation_state or {}
        self.agent = agent


class FakeAgent:
    """Records how an agent was built, and replays `script` when streamed."""

    built: list[FakeAgent] = []
    script: list = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.messages = []
        self.prompt = None
        self.stream_kwargs = None
        FakeAgent.built.append(self)

    async def stream_async(self, prompt, **kwargs):
        self.prompt = prompt
        self.stream_kwargs = kwargs
        for event in FakeAgent.script:
            if isinstance(event, Exception):
                raise event
            yield event


def passthrough_tool(func=None, **_kwargs):
    """Stand-in for strands' @tool decorator: return the function unchanged."""
    if func is None:
        return lambda f: f
    return func


def install(monkeypatch) -> None:
    """Stub external packages and drop orchestrator modules so they re-import."""
    monkeypatch.syspath_prepend(str(ORCHESTRATOR))
    FakeAgent.built = []
    FakeAgent.script = []

    def stub(name, **attrs):
        module = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(module, key, value)
        monkeypatch.setitem(sys.modules, name, module)
        return module

    stub("boto3", Session=lambda **kw: object(), client=lambda *a, **k: None)
    strands = stub("strands", tool=passthrough_tool, Agent=FakeAgent, ToolContext=ToolContext)
    strands.models = stub("strands.models", BedrockModel=lambda **kw: ("model", kw.get("model_id")))
    strands.tools = stub("strands.tools")
    strands.tools.mcp = stub("strands.tools.mcp", MCPClient=object)
    stub("mcp_proxy_for_aws")
    stub("mcp_proxy_for_aws.client", aws_iam_streamablehttp_client=lambda *a, **k: None)
    stub("bedrock_agentcore")
    stub("bedrock_agentcore.runtime", BedrockAgentCoreApp=_FakeApp)
    stub(
        "config",
        AWS_REGION="us-east-1",
        REGISTRY_ENDPOINT="",
        DEFAULT_MODEL_ID=DEFAULT_MODEL,
        MAX_OUTPUT_TOKENS=4096,
        GUARDRAIL_ID="",
        GUARDRAIL_VERSION="DRAFT",
    )
    for name in _OWN_MODULES:
        if name != "config":
            monkeypatch.delitem(sys.modules, name, raising=False)


class _FakeApp:
    def entrypoint(self, func):
        return func

    def run(self):
        pass
