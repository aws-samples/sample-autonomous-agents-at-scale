"""The orchestrator and a skill runner on the real Strands agent loop, with scripted models.

The unit tests stub Strands out. These run the actual framework, so they cover what
stubs cannot: steps streamed from inside a tool, structured output ending the
runner's loop, invocation state reaching tools, and usage metadata. No AWS call is
made: the catalog, the Gateway and the models are replaced.

They need the orchestrator's runtime dependencies, so they skip when Strands is not
installed:

    pip install -r agents/orchestrator/requirements.txt
    python -m pytest tests/integration -q
"""

import asyncio
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("strands")
from strands.models.model import Model  # noqa: E402

ORCHESTRATOR = Path(__file__).resolve().parents[2] / "agents" / "orchestrator"
SECRET = "SKILL-BODY-MARKER"

SKILL_MD = f"""---
name: finops-analysis
description: Reports spend.
allowed-tools: finops___get_cost_breakdown
metadata:
  agentcore-model: skill-model
---
# FinOps Analysis
{SECRET}: run finops___get_cost_breakdown, then summarize.
"""

RECORD = {
    "recordId": "REC123",
    "name": "finops-analysis",
    "recordType": "SKILL",
    "description": "Reports spend.",
    "descriptors": {"agentSkillsDefinition": {"additionalData": {"skillMd": {"data": SKILL_MD}}}},
}


class Scripted(Model):
    """Replays turns: ("text", str) or ("tool", name, input). Records what it was sent."""

    def __init__(self, turns, label):
        self.turns = list(turns)
        self.label = label
        self.system_prompts: list[str] = []
        self.messages: list[str] = []

    def update_config(self, **kwargs):
        pass

    def get_config(self):
        return {"model_id": self.label}

    def structured_output(self, *args, **kwargs):
        raise NotImplementedError

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        self.system_prompts.append(system_prompt or "")
        self.messages.append(json.dumps(messages, default=str))
        kind, *rest = self.turns.pop(0)
        yield {"messageStart": {"role": "assistant"}}
        if kind == "text":
            yield {"contentBlockDelta": {"delta": {"text": rest[0]}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "end_turn"}}
        else:
            name, tool_input = rest
            tool_use = {"toolUseId": f"{self.label}-{len(self.turns)}", "name": name}
            yield {"contentBlockStart": {"start": {"toolUse": tool_use}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(tool_input)}}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "tool_use"}}
        usage = {"inputTokens": 100, "outputTokens": 10, "totalTokens": 110}
        yield {"metadata": {"usage": usage, "metrics": {"latencyMs": 5}}}


@pytest.fixture
def orchestrator(monkeypatch):
    """Import the real orchestrator with the catalog and Gateway replaced."""
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("REGISTRY_ID", "test")
    monkeypatch.syspath_prepend(str(ORCHESTRATOR))
    for name in list(sys.modules):
        if name in ("agent", "config", "gateway", "skills", "skill_runner", "model_policy",
                    "delegation", "system_prompt") or name.startswith("_platform"):
            monkeypatch.delitem(sys.modules, name)

    import agent
    import skill_runner
    import skills
    from _platform import scoped_tools
    from _platform.registry import GatewayScope

    class Catalog:
        def search(self, query, record_type, max_results=10):
            return [RECORD] if record_type == "SKILL" else []

        def discover_agents(self, query, max_results=5):
            return []

        def resolve_tools(self, allowed, scope=""):
            return GatewayScope("https://gw.example/mcp", list(allowed))

        def find_agent(self, name):
            return None

    calls = []

    def execute(url, name, args):
        calls.append((url, name))
        return json.dumps({"total_cost_usd": 47832.15})

    monkeypatch.setattr(skills, "registry", lambda: Catalog())
    monkeypatch.setattr(skill_runner, "registry", lambda: Catalog())
    monkeypatch.setattr(scoped_tools, "gateway_execute", execute)
    agent.calls = calls
    return agent


def _use_models(monkeypatch, orchestrator, models):
    """Serve scripted models by model id, as build_bedrock_model would."""
    import model_policy
    import skill_runner

    def build(model_id):
        return models[model_id] if model_id in models else models["default"]

    for module in (orchestrator, model_policy, skill_runner):
        monkeypatch.setattr(module, "build_bedrock_model", build)


def _invoke(orchestrator, prompt):
    async def collect():
        return [e async for e in orchestrator.invoke({"prompt": prompt})]

    return asyncio.run(collect())


def test_a_skill_runs_outside_the_orchestrator(orchestrator, monkeypatch):
    lead = Scripted(
        [
            ("tool", "search_catalog", {"query": "last month spend"}),
            ("tool", "run_skill", {"skill_ref": "REC123", "task": "Spend?", "context": "none"}),
            ("text", "You spent $47,832.15 last month."),
        ],
        "lead",
    )
    runner = Scripted(
        [
            ("tool", "execute_gateway_tool", {"tool_name": "finops___get_cost_breakdown"}),
            ("tool", "SkillOutcome", {
                "status": "completed", "answer": "Total $47,832.15",
                "facts": ["47,832.15 USD"], "caveats": [],
            }),
        ],
        "skill-model",
    )
    _use_models(monkeypatch, orchestrator, {"default": lead, "skill-model": runner})

    events = _invoke(orchestrator, "What did we spend last month?")

    steps = [e for e in events if e.get("type") == "step"]
    assert [s["event"] for s in steps] == [
        "catalog_search", "skill_run_started", "model_selected", "tool_executed",
        "skill_run_completed",
    ]
    assert [s.get("scope") for s in steps] == [None, None, "skill", "skill", None]
    assert orchestrator.calls == [("https://gw.example/mcp", "finops___get_cost_breakdown")]

    # The skill reached the runner, and never the orchestrator's model or history.
    assert SECRET in runner.system_prompts[0]
    assert not any(SECRET in text for text in lead.system_prompts + lead.messages)
    history = json.dumps(orchestrator._agent.messages, default=str)
    assert SECRET not in history and "47,832.15 USD" in history
    # The runner started from the task alone.
    assert "last month spend" not in runner.messages[0]

    usage = next(e for e in events if e.get("type") == "usage")
    calls = {(row["role"], row["model"]): row["calls"] for row in usage["byModel"]}
    assert calls[("runner", "skill-model")] == 2  # one tool call, then the outcome
    assert calls[("orchestrator", orchestrator.DEFAULT_MODEL_ID)] == 3


def test_a_reference_that_was_not_discovered_is_refused(orchestrator, monkeypatch):
    lead = Scripted(
        [
            ("tool", "run_skill", {"skill_ref": "INVENTED", "task": "x", "context": "none"}),
            ("text", "done"),
        ],
        "lead",
    )
    _use_models(monkeypatch, orchestrator, {"default": lead})
    _invoke(orchestrator, "x")
    assert "not a skill discovered in this request" in lead.messages[1]
