"""Tests for per-call token accounting, the measurement behind the cost story."""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "aaas_usage", ROOT / "agents" / "orchestrator" / "_platform" / "usage.py"
)
usage = importlib.util.module_from_spec(spec)
# A dataclass looks its module up in sys.modules while it is being defined.
sys.modules[spec.name] = usage
spec.loader.exec_module(usage)


def _metadata(inp, out, latency=10, cache_read=0):
    u = {"inputTokens": inp, "outputTokens": out, "totalTokens": inp + out}
    if cache_read:
        u["cacheReadInputTokens"] = cache_read
    return {"event": {"metadata": {"usage": u, "metrics": {"latencyMs": latency}}}}


def test_records_only_the_chunk_that_closes_a_model_call():
    meter = usage.UsageMeter()
    assert meter.record({"data": "text"}, "orchestrator", "m") is False
    assert meter.record({"event": {"contentBlockDelta": {}}}, "orchestrator", "m") is False
    assert meter.record(_metadata(100, 10), "orchestrator", "m") is True
    assert meter.summary()["totals"]["calls"] == 1


def test_attributes_usage_to_role_and_model():
    meter = usage.UsageMeter()
    meter.record(_metadata(100, 10), "orchestrator", "cheap")
    meter.record(_metadata(120, 12), "orchestrator", "cheap")
    meter.record(_metadata(400, 40, cache_read=50), "runner", "capable")
    rows = {(r["role"], r["model"]): r for r in meter.summary()["byModel"]}
    assert rows[("orchestrator", "cheap")]["calls"] == 2
    assert rows[("orchestrator", "cheap")]["inputTokens"] == 220
    assert rows[("runner", "capable")]["cacheReadInputTokens"] == 50
    totals = meter.summary()["totals"]
    assert totals == {
        "calls": 3,
        "inputTokens": 620,
        "outputTokens": 62,
        "cacheReadInputTokens": 50,
        "cacheWriteInputTokens": 0,
    }


def test_an_empty_meter_summarizes_to_zero():
    assert usage.UsageMeter().summary()["totals"]["calls"] == 0


def test_tolerates_missing_usage_fields():
    meter = usage.UsageMeter()
    meter.record({"event": {"metadata": {}}}, "runner", "m")
    assert meter.summary()["totals"]["inputTokens"] == 0
