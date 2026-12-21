"""Tests for the Lambda tool handlers, using the sample test events.

These verify the Gateway invocation contract: the tool name arrives in
client_context with a target prefix, and the arguments arrive in the event.
"""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EVENTS = ROOT / "tests" / "events"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


finops = _load("finops_handler", ROOT / "tools" / "finops" / "handler.py")
team = _load("team_handler", ROOT / "tools" / "team" / "handler.py")


class FakeContext:
    """Mimics the Gateway-provided Lambda context."""

    def __init__(self, tool_name: str):
        self.client_context = type(
            "ClientContext", (), {"custom": {"bedrockAgentCoreToolName": tool_name}}
        )()


def _event(filename: str) -> dict:
    return json.loads((EVENTS / filename).read_text())


def test_cost_breakdown_returns_the_requested_period():
    event = _event("finops_get_cost_breakdown.json")
    result = finops.handler(event, FakeContext("finops___get_cost_breakdown"))
    assert result["period"] == event["period"]
    assert result["breakdown"]


def test_cost_trend_returns_monthly_series():
    result = finops.handler(
        _event("finops_get_cost_trend.json"), FakeContext("finops___get_cost_trend")
    )
    assert result["monthly_costs"]
    assert "trend" in result


def test_savings_recommendations_needs_no_arguments():
    result = finops.handler({}, FakeContext("finops___get_savings_recommendations"))
    assert result["recommendations"]


def test_team_members_for_a_known_team():
    event = _event("team_get_team_members.json")
    result = team.handler(event, FakeContext("team___get_team_members"))
    assert result["member_count"] == len(result["members"])


def test_unknown_team_returns_an_error():
    result = team.handler({"team_id": "does-not-exist"}, FakeContext("team___get_team_members"))
    assert "error" in result


def test_member_allocation_flags_availability():
    result = team.handler(
        _event("team_get_member_allocation.json"), FakeContext("team___get_member_allocation")
    )
    assert "average_allocation_pct" in result
    assert isinstance(result["members_with_availability"], list)


def test_unknown_tool_name_returns_an_error():
    assert "error" in finops.handler({}, FakeContext("finops___no_such_tool"))


def test_missing_client_context_is_tolerated():
    """A direct invocation without client_context should not raise."""

    class Bare:
        pass

    assert "error" in finops.handler({}, Bare())
