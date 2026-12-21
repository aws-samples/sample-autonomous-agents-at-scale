"""Tests for isolated skill execution (docs/CONCEPTS.md, ADR 003).

What must hold for a skill never to enter the orchestrator's context:
- the orchestrator has no tool that returns a skill's instructions;
- discovery hands out references, and only a reference discovered in the same
  request can run;
- the runner is built fresh, on the skill's model, with only the skill's providers;
- the runner's steps reach the client, its text does not, and the orchestrator
  keeps only the structured outcome.
"""

import asyncio
import importlib
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _orchestrator_stubs as stubs  # noqa: E402

SKILL_MD = """---
name: finops-analysis
description: Reports spend.
allowed-tools: finops___get_cost_breakdown finops___get_cost_trend
metadata:
  agentcore-model: skill-model
  agentcore-agents: cost-estimator
---
# FinOps Analysis
Run the tools, then summarize.
"""

RECORD = {
    "recordId": "REC123",
    "name": "finops-analysis",
    "recordType": "SKILL",
    "description": "Reports spend.",
    "descriptors": {"agentSkillsDefinition": {"additionalData": {"skillMd": {"data": SKILL_MD}}}},
}


@pytest.fixture
def mods(monkeypatch):
    stubs.install(monkeypatch)
    registry = importlib.import_module("_platform.registry")

    class FakeRegistry:
        def search(self, query, record_type, max_results=10):
            return [RECORD] if record_type == "SKILL" else []

        def discover_agents(self, query, max_results=5):
            return []

        def resolve_tools(self, allowed, scope=""):
            return registry.GatewayScope("https://gw.example/mcp", list(allowed))

        def find_agent(self, name):
            return registry.AgentBinding(name=name, endpoint=f"arn:peer/{name}")

    fake = FakeRegistry()
    ns = types.SimpleNamespace(
        registry=registry,
        request=importlib.import_module("_platform.request"),
        skills=importlib.import_module("skills"),
        skill_runner=importlib.import_module("skill_runner"),
        scoped_tools=importlib.import_module("_platform.scoped_tools"),
        gateway=importlib.import_module("gateway"),
        agent=importlib.import_module("agent"),
    )
    monkeypatch.setattr(ns.skills, "registry", lambda: fake)
    monkeypatch.setattr(ns.skill_runner, "registry", lambda: fake)
    return ns


def _context(mods):
    request = mods.request.RequestContext()
    return request, stubs.ToolContext({mods.request.INVOCATION_KEY: request})


def _drain(gen):
    async def collect():
        return [item async for item in gen]

    return asyncio.run(collect())


def _tool_names(agent):
    return {getattr(t, "__name__", str(t)) for t in agent.kwargs["tools"]}


# --- the orchestrator's tool set ----------------------------------------------------


def test_the_orchestrator_has_no_tool_that_returns_a_skill(mods):
    agent = mods.agent.build_agent()
    assert _tool_names(agent) == {"search_catalog", "find_agents", "run_skill", "delegate_to_agent"}


def test_the_orchestrator_stays_on_the_default_model(mods):
    agent = mods.agent.build_agent()
    assert agent.kwargs["model"] == ("model", stubs.DEFAULT_MODEL)


def test_orchestrator_spans_record_its_role(mods):
    agent = mods.agent.build_agent()
    assert agent.kwargs["trace_attributes"] == {"aaas.role": "orchestrator"}


def test_an_empty_prompt_is_rejected(mods):
    events = _drain(mods.agent.invoke({}))
    assert events == [{"type": "error", "message": "Missing 'prompt' in payload."}]


# --- discovery by reference ---------------------------------------------------------


def test_discovery_returns_references_and_keeps_the_record(mods):
    request, ctx = _context(mods)
    result = json.loads(mods.skills.search_catalog("spend", tool_context=ctx))
    assert result["skills"][0]["ref"] == "REC123"
    assert "SKILL.md" not in json.dumps(result) and "Run the tools" not in json.dumps(result)
    assert request.discovered_skills["REC123"] is RECORD


# --- running a skill ----------------------------------------------------------------


def _outcome_event(mods, **fields):
    outcome = mods.skill_runner.SkillOutcome(
        status=fields.get("status", "completed"),
        answer=fields.get("answer", "Total $47,832.15"),
        facts=fields.get("facts", ["47,832.15 USD"]),
    )
    return {"result": types.SimpleNamespace(structured_output=outcome)}


def test_an_undiscovered_reference_is_refused_without_building_a_runner(mods):
    _request, ctx = _context(mods)
    items = _drain(mods.skill_runner.run_skill("INVENTED", "task", "none", ctx))
    assert json.loads(items[-1])["status"] == "failed"
    assert stubs.FakeAgent.built == []


def test_the_runner_is_built_on_the_skills_model_with_only_its_providers(mods):
    request, ctx = _context(mods)
    request.discovered_skills["REC123"] = RECORD
    stubs.FakeAgent.script = [_outcome_event(mods)]

    _drain(mods.skill_runner.run_skill("REC123", "What did we spend?", "none", ctx))

    runner = stubs.FakeAgent.built[-1]
    assert runner.kwargs["model"] == ("model", "skill-model")
    assert "Run the tools, then summarize." in runner.kwargs["system_prompt"]
    assert runner.kwargs["system_prompt"].startswith("YOU ARE WORKING IN COLLABORATIVE MODE")
    assert _tool_names(runner) == {"search_gateway", "execute_gateway_tool", "delegate_to_agent"}
    # The runner gets the task, not the orchestrator's history.
    assert runner.messages == []
    assert "Task: What did we spend?" in runner.prompt
    assert runner.stream_kwargs["structured_output_model"] is mods.skill_runner.SkillOutcome
    # Its model calls are attributed to the run in AgentCore Observability.
    assert runner.kwargs["trace_attributes"] == {
        "aaas.role": "runner", "aaas.skill": "finops-analysis"
    }


def test_the_context_reaches_the_runner_exactly_as_written(mods):
    """Choosing the context is the orchestrator's call; the platform does not alter it."""
    for context in ("Prior plan estimated a 27-31% Savings Plan discount (cost-estimator).", ""):
        request, ctx = _context(mods)
        request.discovered_skills["REC123"] = RECORD
        stubs.FakeAgent.script = [_outcome_event(mods)]
        _drain(mods.skill_runner.run_skill("REC123", "task", context, ctx))
        runner = stubs.FakeAgent.built[-1]
        assert f"Context data: {context}\n" in runner.prompt


def test_runner_steps_are_streamed_and_only_the_outcome_is_returned(mods):
    request, ctx = _context(mods)
    request.discovered_skills["REC123"] = RECORD
    tool_call = {
        "message": {
            "role": "assistant",
            "content": [{"toolUse": {
                "toolUseId": "u1", "name": "execute_gateway_tool",
                "input": {"tool_name": "finops___get_cost_breakdown"},
            }}],
        }
    }
    metadata = {"event": {"metadata": {"usage": {"inputTokens": 50, "outputTokens": 5}}}}
    stubs.FakeAgent.script = [
        {"data": "runner text that must not reach the user"},
        tool_call, tool_call, metadata, _outcome_event(mods),
    ]

    items = _drain(mods.skill_runner.run_skill("REC123", "task", "none", ctx))

    steps = [i for i in items if isinstance(i, dict)]
    assert [s["event"] for s in steps] == [
        "skill_run_started", "model_selected", "tool_executed", "skill_run_completed"
    ]
    assert all(s["scope"] == "skill" for s in steps[1:3])
    assert steps[-1]["status"] == "completed"
    outcome = json.loads(items[-1])
    assert outcome["facts"] == ["47,832.15 USD"]
    assert not any("must not reach" in json.dumps(i) for i in items)
    rows = request.usage.summary()["byModel"]
    assert rows == [{
        "role": "runner", "model": "skill-model", "calls": 1, "inputTokens": 50,
        "outputTokens": 5, "cacheReadInputTokens": 0, "cacheWriteInputTokens": 0, "latencyMs": 0,
    }]


def test_a_failing_runner_returns_a_failed_outcome(mods):
    request, ctx = _context(mods)
    request.discovered_skills["REC123"] = RECORD
    stubs.FakeAgent.script = [RuntimeError("model unavailable")]
    items = _drain(mods.skill_runner.run_skill("REC123", "task", "none", ctx))
    assert items[-2]["status"] == "failed"
    outcome = json.loads(items[-1])
    assert outcome["status"] == "failed" and "model unavailable" in outcome["answer"]


def test_a_runner_without_an_outcome_is_reported_as_failed(mods):
    request, ctx = _context(mods)
    request.discovered_skills["REC123"] = RECORD
    stubs.FakeAgent.script = [{"data": "no structured output"}]
    items = _drain(mods.skill_runner.run_skill("REC123", "task", "none", ctx))
    assert json.loads(items[-1])["status"] == "failed"


# --- tools bound to a skill ---------------------------------------------------------


def _bound(mods, gateway=True, peers=True):
    scope = mods.registry.GatewayScope("https://gw.example/mcp", ["finops___get_cost_breakdown"])
    binding = mods.registry.AgentBinding(name="cost-estimator", endpoint="arn:peer/ce")
    tools = mods.scoped_tools.bind_skill_tools(
        scope if gateway else None, {"cost-estimator": binding} if peers else {}
    )
    return {t.__name__: t for t in tools}


def test_bound_tools_take_no_provider_address(mods):
    import inspect

    for name, func in _bound(mods).items():
        params = set(inspect.signature(func).parameters)
        assert not params & {"gateway_url", "agent_endpoint"}, name


def test_only_resolved_providers_get_tools(mods):
    assert set(_bound(mods, peers=False)) == {"search_gateway", "execute_gateway_tool"}
    assert set(_bound(mods, gateway=False)) == {"delegate_to_agent"}
    assert _bound(mods, gateway=False, peers=False) == {}


def test_a_bound_executor_uses_its_gateway_and_rejects_other_tools(mods, monkeypatch):
    calls = []
    monkeypatch.setattr(
        mods.scoped_tools, "gateway_execute", lambda url, name, args: calls.append((url, name))
        or "{}"
    )
    tools = _bound(mods)
    rejected = tools["execute_gateway_tool"]("team___get_team_members")
    assert "not in the skill's allowed-tools" in rejected
    tools["execute_gateway_tool"]("finops___get_cost_breakdown")
    assert calls == [("https://gw.example/mcp", "finops___get_cost_breakdown")]


def test_a_bound_delegate_reaches_only_the_skills_peers(mods, monkeypatch):
    sent = []
    monkeypatch.setattr(
        mods.scoped_tools, "send_to_peer", lambda endpoint, message: sent.append(endpoint) or "ok"
    )
    tools = _bound(mods)
    assert "not a peer of this skill" in tools["delegate_to_agent"]("someone-else", "m")
    assert tools["delegate_to_agent"]("cost-estimator", "m") == "ok"
    assert sent == ["arn:peer/ce"]


def test_two_runners_do_not_share_a_scope(mods, monkeypatch):
    """Each runner's scope lives in its own tools, never in module state."""
    monkeypatch.setattr(mods.scoped_tools, "gateway_execute", lambda url, name, args: url)
    reg = mods.registry
    first = mods.scoped_tools.bind_skill_tools(reg.GatewayScope("https://a/mcp", ["a___x"]), {})
    second = mods.scoped_tools.bind_skill_tools(reg.GatewayScope("https://b/mcp", ["b___y"]), {})
    run_a = {t.__name__: t for t in first}["execute_gateway_tool"]
    run_b = {t.__name__: t for t in second}["execute_gateway_tool"]
    assert run_a("a___x") == "https://a/mcp"
    assert "not in the skill's allowed-tools" in run_a("b___y")
    assert run_b("b___y") == "https://b/mcp"
