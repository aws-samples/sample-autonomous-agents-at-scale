"""Thin client for the orchestrator hosted on AgentCore Runtime.

This is deliberately peripheral. It holds no agent logic: it invokes the runtime,
relays the streamed events to the browser, and lets the browser turn the agent's
semantic events (skill_run_started, model_selected, gateway_search,
tool_executed, delegated) into labels. Swapping this client for another channel does not change
the core of the sample.

Sessions are per browser, not per process. AgentCore Runtime keeps conversation
context per `runtimeSessionId`, so a single shared id would let one caller's
history leak into another's, and the agent would answer from that history instead
of discovering capabilities and calling tools again.

The client drives the agent with the AWS credentials of this process, so binding
to 127.0.0.1 is not enough: a web page open in the same browser can still send
requests to http://localhost:<port>. Every request is therefore checked by
`_local_origin_only` below (Host, Origin and Sec-Fetch-Site), and the endpoints
that invoke or reset the agent also require the SameSite=Strict session cookie,
which a browser never attaches to a request another site initiates.

Usage:
    export AGENT_RUNTIME_ARN=<orchestrator runtime ARN>
    python frontend/server.py
"""

from __future__ import annotations

import json
import logging
import os
import secrets
from pathlib import Path

import boto3
from botocore.config import Config
from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent
REGION = os.environ.get("AWS_REGION", "us-east-1")

# Port 8001 by default, and configurable. Serving a different UI from an origin
# a browser has cached (127.0.0.1:8000 is a common default) leads to the old
# page running against the new server, which looks like an agent bug.
PORT = int(os.environ.get("PORT", "8001"))

# The only Host values and origins this client answers to. Checking Host defeats
# DNS rebinding (a hostile name re-pointed at 127.0.0.1 still sends its own name
# in Host); checking Origin rejects requests a page on another origin initiates.
ALLOWED_HOSTS = frozenset({f"127.0.0.1:{PORT}", f"localhost:{PORT}"})
ALLOWED_ORIGINS = frozenset(f"http://{host}" for host in ALLOWED_HOSTS)

# Set AGENT_RUNTIME_ARN to pin a specific runtime. Left unset, the client finds the
# orchestrator in the account it is authenticated against, so starting the demo needs
# no arguments and no account id is baked into the source.
ORCHESTRATOR_RUNTIME_NAME = os.environ.get("ORCHESTRATOR_RUNTIME_NAME", "orchestrator")

# Cookie that ties a browser to one runtime session.
SESSION_COOKIE = "aaas_session"

app = FastAPI(title="Autonomous Agents at Scale - demo client")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

logger = logging.getLogger("aaas.frontend")


def _forbidden() -> JSONResponse:
    return JSONResponse({"status": "forbidden"}, status_code=403)


@app.middleware("http")
async def _local_origin_only(request: Request, call_next):
    """Reject any request that did not come from this client's own page.

    - Host must be 127.0.0.1 or localhost on the configured port (DNS rebinding).
    - Origin, when the browser sends one, must be that same origin (CSRF from a
      cross-origin fetch, form post or EventSource).
    - Sec-Fetch-Site, when sent, must be same-origin or none (a typed URL). This
      covers requests that carry no Origin, such as an <img> or <script> tag.
    """
    host = request.headers.get("host", "").lower()
    origin = request.headers.get("origin")
    fetch_site = request.headers.get("sec-fetch-site")
    if host not in ALLOWED_HOSTS:
        logger.warning("Rejected request with Host %r", host)
        return _forbidden()
    if origin is not None and origin.lower() not in ALLOWED_ORIGINS:
        logger.warning("Rejected request with Origin %r", origin)
        return _forbidden()
    if fetch_site is not None and fetch_site not in ("same-origin", "none"):
        logger.warning("Rejected request with Sec-Fetch-Site %r", fetch_site)
        return _forbidden()
    return await call_next(request)


def _set_session_cookie(response: Response) -> None:
    # HttpOnly: page scripts cannot read it. SameSite=Strict: the browser never
    # attaches it to a request another site initiates, which is why /chat and
    # /reset require it. Not Secure, because the client serves plain HTTP on
    # loopback only.
    response.set_cookie(
        SESSION_COOKIE, _new_session_id(), httponly=True, samesite="strict", path="/"
    )

# A long turn (a composite skill with two A2A peers, re-run with a full history) can
# go more than the default 60s between streamed chunks. Raise the read timeout so the
# client does not abort a run the agent is still working on, and do not auto-retry a
# streaming invoke.
_client = boto3.client(
    "bedrock-agentcore",
    region_name=REGION,
    config=Config(read_timeout=300, connect_timeout=10, retries={"max_attempts": 0}),
)

_runtime_arn: str | None = None


def runtime_arn() -> str:
    """Return the orchestrator's ARN, discovering it on first use.

    Resolved lazily and cached: the lookup needs credentials, and doing it at import
    time would make the module fail to load when they are missing or expired.
    """
    global _runtime_arn
    if _runtime_arn is not None:
        return _runtime_arn

    configured = os.environ.get("AGENT_RUNTIME_ARN", "").strip()
    if configured:
        _runtime_arn = configured
        return _runtime_arn

    control = boto3.client("bedrock-agentcore-control", region_name=REGION)
    # Paginate: the runtime is not necessarily on the first page.
    for page in control.get_paginator("list_agent_runtimes").paginate():
        for runtime in page.get("agentRuntimes", []):
            name = runtime.get("agentRuntimeName", "")
            if name == ORCHESTRATOR_RUNTIME_NAME or name.startswith(
                f"{ORCHESTRATOR_RUNTIME_NAME}-"
            ):
                _runtime_arn = runtime["agentRuntimeArn"]
                return _runtime_arn

    raise RuntimeError(
        f"No AgentCore Runtime named '{ORCHESTRATOR_RUNTIME_NAME}' in {REGION}. "
        "Deploy the sample with ./deploy.sh, or set AGENT_RUNTIME_ARN."
    )


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


def _new_session_id() -> str:
    # Unguessable (256 bits from the OS CSPRNG), so one browser cannot address
    # another's runtime session. AgentCore requires at least 33 characters; this
    # is 66.
    return f"s-{secrets.token_hex(32)}"


@app.get("/")
def index(request: Request):
    """Serve the UI, assigning a session to this browser if it has none.

    Caching is disabled so an edited UI is picked up on a plain reload. Without
    this, a stale copy of the page is easy to mistake for a broken agent.
    """
    response = FileResponse(
        ROOT / "static" / "index.html",
        headers={"Cache-Control": "no-store, must-revalidate"},
    )
    if not request.cookies.get(SESSION_COOKIE):
        _set_session_cookie(response)
    return response


@app.get("/health")
def health():
    """Report whether the orchestrator could be resolved, and which one."""
    try:
        arn = runtime_arn()
        return {"status": "ok", "region": REGION, "runtime": arn.split("/")[-1]}
    except Exception:
        # Detail goes to the server log, not the response, to avoid echoing
        # anything an exception message might carry.
        logger.exception("Health check failed to resolve the runtime")
        return {
            "status": "error",
            "region": REGION,
            "detail": "Runtime could not be resolved. Check the server logs.",
        }


@app.post("/reset")
def reset(request: Request, response: Response):
    """Start a new runtime session, which clears the conversation context."""
    if not request.cookies.get(SESSION_COOKIE):
        return _forbidden()
    _set_session_cookie(response)
    return {"status": "reset"}


@app.get("/chat")
def chat(q: str, request: Request):
    """Invoke the runtime and relay its streamed events to the browser."""
    # Required, never minted here: the cookie is SameSite=Strict, so a request
    # without it was not initiated by this client's page (or the page was never
    # loaded). Reload the page to get one.
    session_id = request.cookies.get(SESSION_COOKIE)
    if not session_id:
        return _forbidden()
    payload = {"prompt": q}

    def generate():
        try:
            response = _client.invoke_agent_runtime(
                agentRuntimeArn=runtime_arn(),
                runtimeSessionId=session_id,
                payload=json.dumps(payload).encode("utf-8"),
            )
            # Each chunk is relayed as-is, so the agent's event contract stays the
            # single source of truth and the client only maps events to labels.
            for line in response["response"].iter_lines():
                if not line:
                    continue
                text = line.decode("utf-8") if isinstance(line, bytes) else str(line)
                text = text[len("data: "):] if text.startswith("data: ") else text
                try:
                    yield _sse(json.loads(text))
                except json.JSONDecodeError:
                    yield _sse({"type": "text", "data": text})
            yield _sse({"type": "done"})
        except Exception:
            # Log the full detail server-side only. The client gets a generic
            # message: an SDK exception can embed request details, including the
            # user's prompt, and echoing it back to the browser would leak it.
            logger.exception("Runtime invocation failed")
            yield _sse(
                {
                    "type": "error",
                    "message": "An error occurred. Check the server logs for details.",
                }
            )

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        # Disable proxy buffering so steps render as they happen.
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


if __name__ == "__main__":
    import uvicorn

    # Started with `uvicorn frontend.server:app` instead, set PORT to the port you
    # pass to uvicorn, or the Host check rejects every request.
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
