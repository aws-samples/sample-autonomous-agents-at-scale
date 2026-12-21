"""Tests for SKILL.md frontmatter parsing and spec conformance.

These cover the two governance decisions the platform reads from a skill (the
validated model and the tools it may use) and assert that the catalog's skills
conform to the Agent Skills specification: only the six defined top-level fields,
with our extensions confined to `metadata`.
"""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = ROOT / "agents" / "orchestrator" / "_platform" / "frontmatter.py"

spec = importlib.util.spec_from_file_location("frontmatter", MODULE_PATH)
frontmatter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(frontmatter)
parse_frontmatter = frontmatter.parse_frontmatter
split_tool_list = frontmatter.split_tool_list

# The complete set of top-level fields the Agent Skills spec defines.
SPEC_FIELDS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}


def test_parses_spec_fields_and_metadata_block():
    md = """---
name: finops-analysis
description: Analyzes AWS cloud cost.
compatibility: Requires the enterprise-tools-gateway MCP server.
allowed-tools: finops___get_cost_breakdown finops___get_cost_trend
metadata:
  agentcore-model: global.anthropic.claude-sonnet-5
---

# Body
"""
    data = parse_frontmatter(md)
    assert data["name"] == "finops-analysis"
    assert data["compatibility"].startswith("Requires the enterprise-tools-gateway")
    assert data["metadata"] == {"agentcore-model": "global.anthropic.claude-sonnet-5"}
    assert split_tool_list(data["allowed-tools"]) == [
        "finops___get_cost_breakdown",
        "finops___get_cost_trend",
    ]


def test_metadata_block_does_not_swallow_later_fields():
    md = """---
metadata:
  agentcore-model: nova
name: after-metadata
---
"""
    data = parse_frontmatter(md)
    assert data["metadata"] == {"agentcore-model": "nova"}
    assert data["name"] == "after-metadata"


def test_returns_empty_dict_without_frontmatter():
    assert parse_frontmatter("# Just a heading\n") == {}


def test_keeps_colons_inside_values():
    """Model ids contain colons, so only the first colon separates key and value."""
    md = "---\nmetadata:\n  agentcore-model: global.anthropic.claude-haiku-4-5-20251001-v1:0\n---\n"
    metadata = parse_frontmatter(md)["metadata"]
    assert metadata["agentcore-model"] == "global.anthropic.claude-haiku-4-5-20251001-v1:0"


def test_split_tool_list_handles_empty_and_comma_separated():
    assert split_tool_list("") == []
    assert split_tool_list(None) == []
    assert split_tool_list("a___b, c___d") == ["a___b", "c___d"]


def _catalog_skills():
    return sorted((ROOT / "registry" / "skills").glob("*/SKILL.md"))


def test_catalog_skills_use_only_spec_fields():
    """Extensions must live in `metadata`, not as new top-level fields."""
    skills = _catalog_skills()
    assert skills, "no SKILL.md files found in the catalog"
    for path in skills:
        data = parse_frontmatter(path.read_text())
        unknown = set(data) - SPEC_FIELDS
        assert not unknown, f"{path.parent.name} has non-spec fields: {unknown}"


def test_catalog_skills_declare_name_description_and_model():
    for path in _catalog_skills():
        data = parse_frontmatter(path.read_text())
        assert data.get("name") == path.parent.name, f"{path} name must match its directory"
        assert data.get("description"), f"{path} is missing description"
        metadata = data.get("metadata") or {}
        assert metadata.get("agentcore-model"), f"{path} is missing agentcore-model in metadata"


def test_catalog_skills_declare_a_provider():
    """A skill must declare providers: gateway tools, peer agents, or both."""
    for path in _catalog_skills():
        data = parse_frontmatter(path.read_text())
        metadata = data.get("metadata") or {}
        has_tools = bool(split_tool_list(data.get("allowed-tools")))
        has_agents = bool(split_tool_list(metadata.get("agentcore-agents")))
        assert has_tools or has_agents, f"{path.parent.name} declares no provider"
        assert data.get("compatibility"), f"{path.parent.name} must declare its scope"


def test_no_skill_exists_only_to_delegate():
    """ADR 002: plain delegation needs no skill.

    A skill whose only provider is a single peer adds no procedure, so the peer
    should be discovered straight from the catalog instead.
    """
    for path in _catalog_skills():
        data = parse_frontmatter(path.read_text())
        metadata = data.get("metadata") or {}
        tools = split_tool_list(data.get("allowed-tools"))
        agents = split_tool_list(metadata.get("agentcore-agents"))
        if not tools and len(agents) == 1:
            raise AssertionError(
                f"{path.parent.name} only wraps the peer '{agents[0]}'. "
                "Delete the skill and let the orchestrator discover the agent card."
            )


def test_orchestration_skill_declares_tools_and_peers():
    """The catalog should carry at least one skill that orchestrates a mixed flow."""
    orchestrating = []
    for path in _catalog_skills():
        data = parse_frontmatter(path.read_text())
        metadata = data.get("metadata") or {}
        if split_tool_list(data.get("allowed-tools")) and split_tool_list(
            metadata.get("agentcore-agents")
        ):
            orchestrating.append(path.parent.name)
    assert orchestrating, "no skill demonstrates orchestrating both tools and peers"


def test_tool_names_carry_the_target_prefix():
    """Skills reference full tool names, as the Gateway exposes them (ADR 001)."""
    for path in _catalog_skills():
        data = parse_frontmatter(path.read_text())
        for name in split_tool_list(data.get("allowed-tools")):
            assert "___" in name, f"{path.parent.name}: '{name}' lacks the target prefix"
