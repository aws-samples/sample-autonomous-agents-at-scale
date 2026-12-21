"""AgentCore Registry access and provider resolution.

All Registry-specific plumbing lives here: talking to the Registry MCP endpoint,
reading record descriptors, and the schema-path digging needed to extract skills,
tool inventories, and agent cards. The concept files call the small, clean
functions exposed here and never see the raw record schema.

Resolution model (see docs/CONCEPTS.md, ADR 001): a skill declares a scope
(`compatibility`) and the full tool names it may use (`allowed-tools`). The
platform finds the MCP record whose tool inventory contains those names and
returns its Gateway URL. Matching is by exact name, so resolution does not depend
on how the Registry indexes semantic search.

NOTE: the JSON paths inside record descriptors follow the documented AgentCore
Registry schema and may need adjustment against the live API. All such parsing is
contained here so the concept files stay stable.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from config import REGISTRY_ENDPOINT

from _platform.frontmatter import parse_frontmatter, split_tool_list
from _platform.mcp_session import extract_text, make_iam_mcp_client

# Metadata keys this sample reads from a skill's `metadata` block. Prefixed to
# avoid collisions with other clients, as the Agent Skills spec recommends.
MODEL_KEY = "agentcore-model"
# Peers a skill orchestrates, space-separated. Only skills that define a multi-step
# flow use this; plain delegation needs no skill at all (see ADR 002).
AGENTS_KEY = "agentcore-agents"


@dataclass
class Skill:
    """A governed skill contract read from the catalog."""

    name: str
    model: str
    instructions: str
    scope: str = ""
    allowed_tools: list[str] = field(default_factory=list)
    agents: list[str] = field(default_factory=list)


@dataclass
class GatewayScope:
    """A resolved tool capability: which Gateway, and which tools are authorized."""

    gateway_url: str
    allowed_tools: list[str]


@dataclass
class AgentBinding:
    """A resolved peer agent: where to reach it and what it advertises.

    `skills` comes from the A2A agent card, which is the peer's own statement of
    what it can do. That is why plain delegation does not need a skill record: the
    card is already the capability contract.
    """

    name: str
    endpoint: str
    description: str = ""
    skills: list[str] = field(default_factory=list)


class RegistryClient:
    """Thin wrapper over the Registry MCP endpoint (agent-registry namespace)."""

    def __init__(self) -> None:
        if not REGISTRY_ENDPOINT:
            raise RuntimeError("REGISTRY_ID is not set; cannot reach the Registry.")
        self._mcp = make_iam_mcp_client(REGISTRY_ENDPOINT, aws_service="agent-registry")

    # ---- low-level catalog queries -------------------------------------------------

    def search(self, query: str, record_type: str, max_results: int = 10) -> list[dict]:
        """Public catalog search, used by the agent's discovery tool."""
        return self._search(query, record_type, max_results)

    def _search(self, query: str, record_type: str, max_results: int = 10) -> list[dict]:
        with self._mcp as client:
            result = client.call_tool_sync(
                tool_use_id="registry-search",
                name="search_discoverable_registry_records",
                arguments={
                    "searchQuery": query,
                    "maxResults": max_results,
                    "filter": {"recordType": {"$eq": record_type}},
                },
            )
        return _records_from_payload(extract_text(result))

    # ---- high-level, concept-facing API --------------------------------------------

    def resolve_tools(self, allowed_tools: list[str], scope: str = "") -> GatewayScope | None:
        """Resolve a skill's tool names to the Gateway that serves them.

        The tool inventory lives on the MCP record, so the match happens at the
        catalog level, before connecting to any Gateway. The scope text narrows the
        search, which matters because the target prefix is unique within a gateway
        but not across gateways.
        """
        if not allowed_tools:
            return None

        wanted = {name.strip() for name in allowed_tools if name.strip()}
        names = " ".join(sorted(wanted))
        # Semantic search only proposes candidates; the match itself is by exact tool
        # name. A long scope can return no MCP record at all (a scope that also names
        # A2A peers did), so fall back to the tool names alone before giving up.
        queries = [f"{scope} {names}".strip(), names]

        best: GatewayScope | None = None
        for query in dict.fromkeys(queries):
            for record in self._search(query, record_type="MCP"):
                gateway_url = _mcp_endpoint(record)
                if not gateway_url:
                    continue
                available = set(_mcp_tool_names(record))
                matched = sorted(wanted & available)
                if not matched:
                    continue
                # Prefer a record that serves every requested tool.
                if len(matched) == len(wanted):
                    return GatewayScope(gateway_url=gateway_url, allowed_tools=matched)
                if best is None or len(matched) > len(best.allowed_tools):
                    best = GatewayScope(gateway_url=gateway_url, allowed_tools=matched)
        return best

    def find_agent(self, agent_name: str) -> AgentBinding | None:
        """Resolve a peer by name, for a skill that orchestrates specific agents."""
        if not agent_name:
            return None
        records = self._search(agent_name, record_type="AGENT")
        record = _best_name_match(records, agent_name)
        return _binding_from_record(record) if record else None

    def discover_agents(self, query: str, max_results: int = 5) -> list[AgentBinding]:
        """Find peers by capability, straight from the catalog.

        This is the A2A "curated registry" discovery strategy: query the catalog and
        get back agent cards. It needs no skill record, because the card is already
        the capability contract.
        """
        bindings = []
        for record in self._search(query, record_type="AGENT", max_results=max_results):
            binding = _binding_from_record(record)
            if binding:
                bindings.append(binding)
        return bindings


def record_ref(record: dict) -> str:
    """The stable reference to a catalog record: its record id.

    Discovery hands this to the model instead of the skill's content, so the
    orchestrator can name a skill without ever loading it.
    """
    return str(record.get("recordId") or "").strip()


def skill_from_record(record: dict) -> Skill:
    """Read a skill contract from a SKILL record already returned by the catalog."""
    skill_md = _skill_markdown(record)
    fm = parse_frontmatter(skill_md)
    metadata = fm.get("metadata") or {}
    if not isinstance(metadata, dict):
        metadata = {}

    return Skill(
        name=str(fm.get("name") or record.get("name", "")).strip(),
        model=str(metadata.get(MODEL_KEY, "")).strip(),
        instructions=skill_md,
        scope=str(fm.get("compatibility", "")).strip(),
        allowed_tools=split_tool_list(fm.get("allowed-tools")),
        agents=split_tool_list(metadata.get(AGENTS_KEY)),
    )


# ---- payload and schema helpers (isolated schema knowledge) ------------------------


def _records_from_payload(text: str) -> list[dict]:
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return []
    if isinstance(payload, list):
        return payload
    return payload.get("registryRecords") or payload.get("records") or []


def _names(record: dict) -> list[str]:
    return [
        str(record.get("name", "")).strip().lower(),
        str(record.get("displayName", "")).strip().lower(),
    ]


def _best_name_match(records: list[dict], target: str) -> dict | None:
    want = target.strip().lower()
    for record in records:
        if want in _names(record):
            return record
    for record in records:
        if any(want in name for name in _names(record) if name):
            return record
    return records[0] if records else None


def _skill_markdown(record: dict) -> str:
    skill_def = (record.get("descriptors", {}) or {}).get("agentSkillsDefinition", {}) or {}
    skill_md = (skill_def.get("additionalData", {}) or {}).get("skillMd", {}) or {}
    return skill_md.get("data", "") or ""


def _mcp_server(record: dict) -> dict:
    """Parse the MCP record's server definition, tolerating both shapes.

    A record created inline carries the definition as a JSON string in `data`; a
    URL-synchronized record may expose it as a nested object.
    """
    descriptor = (record.get("descriptors", {}) or {}).get("mcpServer", {}) or {}
    raw = descriptor.get("data")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw:
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return {}
    server = descriptor.get("server")
    return server if isinstance(server, dict) else {}


def _mcp_endpoint(record: dict) -> str:
    """Read the Gateway URL from the MCP record's server definition."""
    server = _mcp_server(record)
    remotes = server.get("remotes") or []
    if remotes and isinstance(remotes[0], dict):
        return remotes[0].get("url", "")
    return server.get("url", "")


def _mcp_tool_names(record: dict) -> list[str]:
    """Read the tool inventory from the MCP record.

    Synchronization stores the inventory at
    `descriptors.mcpServer.additionalData.tools.data` as a JSON list, with names
    exactly as the Gateway exposes them (`${target}___${tool}`). Verified against a
    live registry. Falls back to a `tools` key on the server definition for records
    published inline.
    """
    descriptor = (record.get("descriptors", {}) or {}).get("mcpServer", {}) or {}
    raw = ((descriptor.get("additionalData", {}) or {}).get("tools", {}) or {}).get("data")
    tools: object = None
    if raw:
        if isinstance(raw, list | dict):
            tools = raw
        else:
            try:
                tools = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                tools = None
    if tools is None:
        tools = _mcp_server(record).get("tools")
    if isinstance(tools, dict):
        tools = tools.get("tools")
    if not isinstance(tools, list):
        return []

    names = []
    for tool in tools:
        if isinstance(tool, dict) and tool.get("name"):
            names.append(str(tool["name"]))
        elif isinstance(tool, str):
            names.append(tool)
    return names


def _agent_card(record: dict) -> dict:
    """Parse the A2A agent card from the record.

    The descriptor is `a2aAgentCard` and the card is a JSON string in `data`
    (verified against the live API).
    """
    descriptor = (record.get("descriptors", {}) or {}).get("a2aAgentCard", {}) or {}
    card = descriptor.get("data") or {}
    if isinstance(card, str):
        try:
            card = json.loads(card)
        except (json.JSONDecodeError, TypeError):
            return {}
    return card if isinstance(card, dict) else {}


def _clean_endpoint(raw: object) -> str:
    """Extract a single runtime ARN from a card's url field.

    Defensive on purpose: a card published with a stray line or word would otherwise
    be handed to the model as-is, and the delegation would fail with an opaque error.
    """
    value = str(raw or "").strip()
    if not value:
        return ""
    tokens = [t for t in value.split() if t.startswith("arn:")]
    if tokens:
        return tokens[0]
    # Not an ARN: could be a plain https endpoint, which is valid A2A.
    return value if value.startswith("http") else ""


def _agent_endpoint(record: dict) -> str:
    """Read the A2A target from the agent card.

    For agents hosted on AgentCore Runtime the card's `url` carries the runtime ARN,
    which is what InvokeAgentRuntime takes.
    """
    card = _agent_card(record)
    return _clean_endpoint(card.get("url") or card.get("endpoint") or "")


def _binding_from_record(record: dict) -> AgentBinding | None:
    """Build a peer binding from an AGENT record, or None if it is not addressable."""
    card = _agent_card(record)
    endpoint = _clean_endpoint(card.get("url") or card.get("endpoint") or "")
    if not endpoint:
        return None

    skills = []
    for skill in card.get("skills") or []:
        if isinstance(skill, dict):
            name = skill.get("name") or skill.get("id")
            if name:
                skills.append(str(name))
        elif isinstance(skill, str):
            skills.append(skill)

    return AgentBinding(
        name=str(card.get("name") or record.get("name", "")),
        endpoint=endpoint,
        description=str(card.get("description") or record.get("description", "")),
        skills=skills,
    )


def base_tool_name(tool_name: str) -> str:
    """Strip the Gateway's target prefix from a tool name.

    The Gateway exposes tools as `${target_name}___${tool_name}`. Used when
    comparing names that may or may not carry the prefix.
    """
    return tool_name.split("___", 1)[1] if "___" in tool_name else tool_name


# Lazy shared instance, created on first use.
_registry_singleton: RegistryClient | None = None


def registry() -> RegistryClient:
    """Return the shared RegistryClient, creating it on first use."""
    global _registry_singleton
    if _registry_singleton is None:
        _registry_singleton = RegistryClient()
    return _registry_singleton
