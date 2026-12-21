"""Token usage per model call, attributed to the agent that made the call.

Comparing skill execution modes needs more than a total: the question is how many
tokens each model receives, and which agent sent them. Every model call ends with a
`metadata` stream chunk carrying the Converse API's usage and latency. Recording that
chunk under (role, model) keeps the measurement independent of how many agents run
and of how the framework aggregates its own metrics.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

USAGE_FIELDS = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheWriteInputTokens")


@dataclass
class _Tally:
    # Field names mirror the Converse API so the summary reads like its source.
    calls: int = 0
    inputTokens: int = 0
    outputTokens: int = 0
    cacheReadInputTokens: int = 0
    cacheWriteInputTokens: int = 0
    latencyMs: int = 0


def metadata_from_event(event: object) -> dict | None:
    """Return the model call's metadata chunk if this stream event is one."""
    if not isinstance(event, dict):
        return None
    chunk = event.get("event")
    if not isinstance(chunk, dict):
        return None
    metadata = chunk.get("metadata")
    return metadata if isinstance(metadata, dict) else None


class UsageMeter:
    """Accumulates usage for one request, keyed by (role, model id)."""

    def __init__(self) -> None:
        self._tallies: dict[tuple[str, str], _Tally] = {}
        self._lock = threading.Lock()

    def record(self, event: object, role: str, model_id: str) -> bool:
        """Record a stream event if it closes a model call. Returns True when it did."""
        metadata = metadata_from_event(event)
        if metadata is None:
            return False
        usage = metadata.get("usage") or {}
        metrics = metadata.get("metrics") or {}
        with self._lock:
            tally = self._tallies.setdefault((role, model_id), _Tally())
            tally.calls += 1
            for name in USAGE_FIELDS:
                setattr(tally, name, getattr(tally, name) + int(usage.get(name, 0) or 0))
            tally.latencyMs += int(metrics.get("latencyMs", 0) or 0)
        return True

    def summary(self) -> dict:
        """Per (role, model) breakdown plus totals, ready to emit as an event."""
        with self._lock:
            rows = [
                {"role": role, "model": model, **vars(tally)}
                for (role, model), tally in self._tallies.items()
            ]
        totals = {name: sum(row[name] for row in rows) for name in ("calls", *USAGE_FIELDS)}
        return {"byModel": rows, "totals": totals}
