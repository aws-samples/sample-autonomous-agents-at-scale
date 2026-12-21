"""Error formatting for diagnosable tool failures.

MCP client failures surface as an ExceptionGroup whose default message
("unhandled errors in a TaskGroup") hides the cause. Unwrapping the group makes
tool errors actionable both for the model and in CloudWatch.
"""

from __future__ import annotations


def describe_exception(exc: BaseException, depth: int = 0) -> str:
    """Return a message that includes nested exception-group causes."""
    label = f"{type(exc).__name__}: {exc}"
    if depth >= 4:
        return label

    nested = list(getattr(exc, "exceptions", ()) or ())
    if not nested and exc.__cause__ is not None:
        nested = [exc.__cause__]

    if not nested:
        return label
    inner = " | ".join(describe_exception(item, depth + 1) for item in nested)
    return f"{label} -> [{inner}]"
