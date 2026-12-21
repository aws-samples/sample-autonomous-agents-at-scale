"""Tests for recovering a Gateway session that ended.

One transport error after start-up closes an MCP client's session for good, and a
cached client then fails every later call. The Gateway call reconnects once on that
specific failure, so one bad call does not disable a Gateway for the life of the
process.
"""

import importlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _orchestrator_stubs as stubs  # noqa: E402

CLOSED = {
    "status": "error",
    "content": [{"text": "RuntimeError: Connection to the MCP server was closed"}],
}
OK = {"status": "success", "content": [{"text": '{"total": 1}'}]}
OTHER_ERROR = {"status": "error", "content": [{"text": "ValidationException: bad input"}]}


class Client:
    def __init__(self, results):
        self.results = list(results)
        self.stopped = False

    def call_tool_sync(self, **_kwargs):
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def stop(self, *_args):
        self.stopped = True


@pytest.fixture
def session(monkeypatch):
    stubs.install(monkeypatch)
    module = importlib.import_module("_platform.mcp_session")
    module._GATEWAY_CLIENTS.clear()
    return module


def _serve(session, monkeypatch, clients):
    """Hand out the given clients in order, as successive connections."""
    pending = list(clients)

    def make(_endpoint, aws_service):
        client = pending.pop(0)
        client.start = lambda: None
        return client

    monkeypatch.setattr(session, "make_iam_mcp_client", make)


def test_a_closed_session_is_replaced_and_the_call_retried(session, monkeypatch):
    dead, fresh = Client([CLOSED]), Client([OK])
    _serve(session, monkeypatch, [dead, fresh])
    assert session.call_gateway("https://gw/mcp", "id", "tool", {}) == OK
    assert dead.stopped
    assert session._GATEWAY_CLIENTS["https://gw/mcp"] is fresh


def test_a_not_running_error_is_also_recovered(session, monkeypatch):
    error = RuntimeError("the client session is not running. Ensure ...")
    _serve(session, monkeypatch, [Client([error]), Client([OK])])
    assert session.call_gateway("https://gw/mcp", "id", "tool", {}) == OK


def test_other_errors_are_returned_without_reconnecting(session, monkeypatch):
    only = Client([OTHER_ERROR])
    _serve(session, monkeypatch, [only])
    assert session.call_gateway("https://gw/mcp", "id", "tool", {}) == OTHER_ERROR
    assert not only.stopped


def test_reconnection_is_attempted_only_once(session, monkeypatch):
    _serve(session, monkeypatch, [Client([CLOSED]), Client([CLOSED])])
    assert session.call_gateway("https://gw/mcp", "id", "tool", {}) == CLOSED


def test_a_healthy_client_is_reused(session, monkeypatch):
    client = Client([OK, OK])
    _serve(session, monkeypatch, [client])
    session.call_gateway("https://gw/mcp", "id", "tool", {})
    session.call_gateway("https://gw/mcp", "id", "tool", {})
    assert session._GATEWAY_CLIENTS["https://gw/mcp"] is client
