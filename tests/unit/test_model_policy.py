"""Tests for the per-capability model selection rule.

These cover the economy of the sample: the orchestrator stays on the economical
default, and each skill runner is built on the model its skill declares.

The orchestrator package imports the Strands runtime and boto3 at module load time.
The tests do not need those, so they are stubbed in ``sys.modules`` before the real
``model_policy`` module is imported. This exercises the actual shipped code without
pulling heavy runtime dependencies, and without resorting to ``exec``.
"""

import importlib
import sys
import types
from pathlib import Path

import pytest

ORCHESTRATOR = Path(__file__).resolve().parents[2] / "agents" / "orchestrator"

DEFAULT = "global.anthropic.claude-haiku-5-5"
CAPABLE = "global.anthropic.claude-sonnet-5-5"


@pytest.fixture
def model_for_skill(monkeypatch):
    """Import the real model_for_skill with heavy external dependencies stubbed out.

    Only leaf external packages are stubbed; the real ``_platform`` package loads from
    disk. Stubs go through monkeypatch so they are removed after the test and cannot
    leak into other test modules (which need the real ``_platform`` package).
    """
    monkeypatch.syspath_prepend(str(ORCHESTRATOR))

    strands_models = types.ModuleType("strands.models")
    strands_models.BedrockModel = object
    strands = types.ModuleType("strands")
    strands.models = strands_models
    boto3 = types.ModuleType("boto3")
    boto3.Session = object
    proxy = types.ModuleType("mcp_proxy_for_aws")
    proxy_client = types.ModuleType("mcp_proxy_for_aws.client")
    proxy_client.aws_iam_streamablehttp_client = lambda *a, **k: None
    strands_tools = types.ModuleType("strands.tools")
    strands_tools_mcp = types.ModuleType("strands.tools.mcp")
    strands_tools_mcp.MCPClient = object
    strands_tools.mcp = strands_tools_mcp
    strands.tools = strands_tools
    config = types.ModuleType("config")
    config.DEFAULT_MODEL_ID = DEFAULT
    config.MAX_OUTPUT_TOKENS = 4096
    config.GUARDRAIL_ID = ""
    config.GUARDRAIL_VERSION = "DRAFT"
    config.AWS_REGION = "us-east-1"
    config.REGISTRY_ENDPOINT = ""

    for name, mod in {
        "strands": strands,
        "strands.models": strands_models,
        "strands.tools": strands_tools,
        "strands.tools.mcp": strands_tools_mcp,
        "boto3": boto3,
        "mcp_proxy_for_aws": proxy,
        "mcp_proxy_for_aws.client": proxy_client,
        "config": config,
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)

    monkeypatch.delitem(sys.modules, "model_policy", raising=False)
    monkeypatch.delitem(sys.modules, "_platform.mcp_session", raising=False)
    return importlib.import_module("model_policy").model_for_skill


def test_a_runner_is_built_on_the_model_its_skill_declares(model_for_skill):
    assert model_for_skill(CAPABLE) == CAPABLE


def test_a_runner_for_a_skill_without_a_model_uses_the_default(model_for_skill):
    assert model_for_skill("") == DEFAULT
    assert model_for_skill("   ") == DEFAULT
