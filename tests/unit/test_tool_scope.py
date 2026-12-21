"""Tests for the authorized-tool scope check and prefix normalization.

The scope check keeps a skill runner inside the intent its skill declared. It
is a contract check, not a security boundary (see docs/CONCEPTS.md, ADR 001).

The orchestrator modules import the Strands runtime, boto3, and the MCP proxy at
load time. The tests do not need those, so they are stubbed in ``sys.modules``
before the real modules are imported. This exercises the shipped functions directly
without pulling heavy runtime dependencies, and without resorting to ``exec``.
"""

import importlib
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ORCHESTRATOR = ROOT / "agents" / "orchestrator"


def _stub(name: str, **attrs: object) -> types.ModuleType:
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module


def _passthrough_tool(func=None, **_kwargs):
    """Stand-in for strands' @tool decorator: return the function unchanged."""
    if func is None:
        return lambda f: f
    return func


def _install_stubs(monkeypatch) -> None:
    """Stub the heavy external dependencies the orchestrator imports at load time.

    Only leaf external packages are stubbed. The real ``_platform`` package and its
    submodules load from disk, so the functions under test are the shipped ones.
    """
    monkeypatch.syspath_prepend(str(ORCHESTRATOR))

    _stub("boto3", Session=object, client=lambda *a, **k: None)
    strands = _stub("strands", tool=_passthrough_tool)
    strands_tools = _stub("strands.tools")
    _stub("strands.tools.mcp", MCPClient=object)
    strands_tools.mcp = sys.modules["strands.tools.mcp"]
    strands.tools = strands_tools
    _stub("mcp_proxy_for_aws")
    _stub("mcp_proxy_for_aws.client", aws_iam_streamablehttp_client=lambda *a, **k: None)
    _stub("config", AWS_REGION="us-east-1", REGISTRY_ENDPOINT="", DEFAULT_MODEL_ID="m")

    # Drop only the modules under test so they re-import against these stubs. The
    # real _platform package is left in place to load from disk.
    for name in ("gateway", "_platform.registry", "_platform.mcp_session"):
        sys.modules.pop(name, None)


@pytest.fixture
def gateway(monkeypatch):
    _install_stubs(monkeypatch)
    return importlib.import_module("gateway")


@pytest.fixture
def base_tool_name(monkeypatch):
    _install_stubs(monkeypatch)
    return importlib.import_module("_platform.registry").base_tool_name


FINOPS_TOOLS = ["finops___get_cost_breakdown", "finops___get_cost_trend"]


def test_base_tool_name_strips_the_target_prefix(base_tool_name):
    assert base_tool_name("finops___get_cost_breakdown") == "get_cost_breakdown"


def test_base_tool_name_is_a_noop_without_a_prefix(base_tool_name):
    assert base_tool_name("get_cost_breakdown") == "get_cost_breakdown"


def _scope_error(gateway, tool_name):
    return gateway.scope_error(tool_name, gateway.authorized_names(FINOPS_TOOLS))


def test_authorized_tool_passes(gateway):
    assert _scope_error(gateway, "finops___get_cost_breakdown") is None


def test_unprefixed_name_of_an_authorized_tool_passes(gateway):
    """The check tolerates either form, so a prefix mismatch is not a false denial."""
    assert _scope_error(gateway, "get_cost_breakdown") is None


def test_tool_outside_the_skill_is_rejected(gateway):
    result = _scope_error(gateway, "team___get_team_members")
    assert result is not None
    assert "not in the skill's allowed-tools" in result


def test_no_scope_means_no_check(gateway):
    """A skill that declares no tools has nothing to enforce."""
    assert gateway.scope_error("anything___at_all", set()) is None


def test_skill_tool_names_match_the_template_target_names():
    """The skills' prefixes must match the target Names declared in the template.

    This is the public contract from ADR 001: renaming a target propagates to the
    skills that reference its tools.
    """
    import re

    template = (ROOT / "infrastructure" / "template.yaml").read_text()
    target_names = set(re.findall(r"GatewayTarget\n    Properties:\n      Name: (\S+)", template))
    assert target_names, "no gateway target names found in the template"

    prefixes = set()
    for path in (ROOT / "registry" / "skills").glob("*/SKILL.md"):
        for line in path.read_text().splitlines():
            if line.startswith("allowed-tools:"):
                for name in line.split(":", 1)[1].split():
                    prefixes.add(name.split("___", 1)[0])
    assert prefixes, "no allowed-tools prefixes found in the catalog"
    assert prefixes <= target_names, (
        f"skills reference unknown targets: {prefixes - target_names}"
    )


# --- peer endpoint hygiene ---------------------------------------------------
# A malformed endpoint publishes fine and only fails at delegation time, so both
# the publisher and the reader guard against it.

GOOD_ARN = "arn:aws:bedrock-agentcore:us-east-1:111122223333:runtime/costEstimator-abc123"


@pytest.fixture
def publisher_clean(monkeypatch):
    _install_stubs(monkeypatch)
    monkeypatch.syspath_prepend(str(ROOT / "registry"))
    sys.modules.pop("setup_registry", None)
    return importlib.import_module("setup_registry")._clean_endpoint


@pytest.fixture
def reader_clean(monkeypatch):
    _install_stubs(monkeypatch)
    return importlib.import_module("_platform.registry")._clean_endpoint


def test_publisher_accepts_a_clean_runtime_arn(publisher_clean):
    assert publisher_clean(GOOD_ARN, "peer") == GOOD_ARN


def test_publisher_strips_surrounding_whitespace(publisher_clean):
    assert publisher_clean(f"  {GOOD_ARN}\n", "peer") == GOOD_ARN


def test_publisher_rejects_the_literal_none(publisher_clean):
    """A shell pipeline that finds nothing yields "None"; that must not be published."""
    for bad in ("None", "", "   "):
        try:
            publisher_clean(bad, "peer")
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} should have been rejected")


def test_publisher_rejects_two_arns_or_extra_lines(publisher_clean):
    """This is the real failure that reached the catalog: two lines in one value."""
    for bad in (f"None\n{GOOD_ARN}", f"{GOOD_ARN}\nNone", f"{GOOD_ARN} {GOOD_ARN}"):
        try:
            publisher_clean(bad, "peer")
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} should have been rejected")


def test_publisher_rejects_a_non_runtime_arn(publisher_clean):
    try:
        publisher_clean("arn:aws:lambda:us-east-1:111122223333:function:f", "peer")
    except ValueError:
        return
    raise AssertionError("a non-runtime ARN should have been rejected")


def test_reader_recovers_the_arn_from_a_contaminated_card(reader_clean):
    """Records already published with a bad url should still resolve."""
    assert reader_clean(f"None\n{GOOD_ARN}") == GOOD_ARN
    assert reader_clean(f"{GOOD_ARN}\nNone") == GOOD_ARN


def test_reader_accepts_a_plain_https_endpoint(reader_clean):
    """A2A peers outside AgentCore are addressed by URL, which stays valid."""
    assert reader_clean("https://peer.example.com/a2a") == "https://peer.example.com/a2a"


def test_reader_returns_empty_for_junk(reader_clean):
    assert reader_clean("None") == ""
    assert reader_clean("") == ""
