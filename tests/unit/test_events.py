"""Tests for the semantic step events shared by the orchestrator and the skill runner.

The agent emits meaning and the client maps it to labels. The orchestrator and the
runner use one mapping, so a step reads the same wherever it happens.
"""

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "events", ROOT / "agents" / "orchestrator" / "_platform" / "events.py"
)
events = importlib.util.module_from_spec(spec)
spec.loader.exec_module(events)


def _tool_use(name, **inp):
    return {"toolUseId": "1", "name": name, "input": inp}


def test_orchestrator_steps_carry_no_scope():
    """The orchestrator's own steps carry no scope field."""
    result = events.step_from_tool_use(
        _tool_use("execute_gateway_tool", tool_name="finops___get_cost_breakdown")
    )
    assert result == {
        "type": "step", "event": "tool_executed", "tool": "finops___get_cost_breakdown"
    }


def test_runner_steps_carry_the_skill_scope_and_name():
    result = events.step_from_tool_use(
        _tool_use("delegate_to_agent", agent_name="cost-estimator", message="m"),
        scope="skill",
        skill_name="cost-optimization-review",
    )
    assert result["event"] == "delegated"
    assert result["agent"] == "cost-estimator"
    assert result["scope"] == "skill"
    assert result["skillName"] == "cost-optimization-review"


def test_a_bound_runner_tool_reports_the_bound_gateway():
    """A runner's search tool takes no URL, so the step gets it from the binding."""
    result = events.step_from_tool_use(
        _tool_use("search_gateway", query="cost"), scope="skill", gateway_url="https://gw/mcp"
    )
    assert result["gateway_url"] == "https://gw/mcp"


def test_run_skill_has_no_step_of_its_own():
    """run_skill reports its start and end from inside, where the skill name is known."""
    assert events.step_from_tool_use(_tool_use("run_skill", skill_ref="r")) is None


def test_unknown_tools_produce_no_step():
    assert events.step_from_tool_use(_tool_use("something_else")) is None


def test_tool_uses_are_read_from_assistant_messages_only():
    message = {"role": "assistant", "content": [{"text": "x"}, {"toolUse": {"toolUseId": "9"}}]}
    assert events.tool_uses_in({"message": message}) == [{"toolUseId": "9"}]
    assert events.tool_uses_in({"message": {**message, "role": "user"}}) == []
    assert events.tool_uses_in({"data": "text"}) == []


def test_only_step_payloads_are_forwarded_from_a_runner():
    """The runner's own text never reaches the client; the reply is the orchestrator's."""
    step = {"type": "step", "event": "tool_executed"}
    assert events.runner_step_in({"tool_stream_event": {"data": step}}) == step
    assert events.runner_step_in({"tool_stream_event": {"data": "final result"}}) is None
    assert events.runner_step_in({"data": "text"}) is None


def test_every_step_event_has_a_ui_label():
    """The UI keeps one label per event the agents can emit."""
    html = (ROOT / "frontend" / "static" / "index.html").read_text()
    block = html.split("const LABELS = {", 1)[1].split("};", 1)[0]
    labels = set(re.findall(r"^\s*(\w+):", block, re.MULTILINE))
    assert labels == set(events.STEP_EVENTS)
