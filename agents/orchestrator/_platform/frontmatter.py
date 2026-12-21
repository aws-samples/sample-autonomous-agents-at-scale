"""Minimal YAML frontmatter parser for SKILL.md files.

Kept small and dependency-free. It handles the subset of YAML the Agent Skills
specification needs: flat string fields plus a one-level `metadata` mapping.

    ---
    name: finops-analysis
    description: Analyzes AWS cloud cost...
    compatibility: Requires the enterprise-tools-gateway MCP server...
    allowed-tools: finops___get_cost_breakdown finops___get_cost_trend
    metadata:
      agentcore-model: global.anthropic.claude-sonnet-5
    ---

Only `metadata` nests, matching the spec, which defines it as a map from string
keys to string values. Everything else is a flat string.
"""

from __future__ import annotations


def parse_frontmatter(markdown: str) -> dict[str, object]:
    """Parse the leading `---` frontmatter block into a dict.

    Returns flat fields as strings and `metadata` as a dict of strings. Returns an
    empty dict when there is no frontmatter block.
    """
    if not markdown.startswith("---"):
        return {}

    parts = markdown.split("---", 2)
    if len(parts) < 3:
        return {}

    data: dict[str, object] = {}
    metadata: dict[str, str] = {}
    in_metadata = False

    for raw_line in parts[1].strip().splitlines():
        if not raw_line.strip():
            continue

        indented = raw_line[0] in (" ", "\t")
        line = raw_line.strip()
        if ":" not in line:
            continue
        key, value = (part.strip() for part in line.split(":", 1))

        # Indented lines belong to the metadata block we are inside.
        if in_metadata and indented:
            metadata[key] = value
            continue

        in_metadata = False
        if key == "metadata" and not value:
            in_metadata = True
            continue
        data[key] = value

    if metadata:
        data["metadata"] = metadata
    return data


def split_tool_list(allowed_tools: object) -> list[str]:
    """Split the spec's space-separated `allowed-tools` string into names.

    Tolerates commas, since authors mix the two conventions, and accepts a list in
    case a future parser returns one.
    """
    if not allowed_tools:
        return []
    if isinstance(allowed_tools, list):
        return [str(item).strip() for item in allowed_tools if str(item).strip()]
    return [name for name in str(allowed_tools).replace(",", " ").split() if name]
