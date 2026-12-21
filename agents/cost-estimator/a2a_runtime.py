"""Serve a Strands A2A agent on AgentCore Runtime, with the required /ping route.

AgentCore Runtime's A2A contract requires a `GET /ping` that returns 200 with
`{"status": "Healthy"}` (runtime-a2a-protocol-contract). Strands' A2AServer builds
the A2A app (agent card, message/send) but does not add that route, so on platform
V2 the health check gets 404 and the runtime never becomes healthy: V2 only takes
the start-up snapshot once /ping reports healthy.

This wraps the A2AServer's Starlette app with a static /ping. The status is a
constant, with no `time_of_last_update`: a timestamp that advances on every ping
would signal a continuous status change and keep the idle session from ever timing
out (same contract note). Kept out of the agent file so the concept stays readable.
"""

from __future__ import annotations

import uvicorn
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

A2A_PORT = 9000


async def _ping(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "Healthy"})


def serve(a2a_server, host: str = "0.0.0.0", port: int = A2A_PORT) -> None:  # nosec B104
    """Serve the A2A agent, adding GET /ping for the runtime health check."""
    app = a2a_server.to_starlette_app()
    app.router.routes.append(Route("/ping", _ping, methods=["GET"]))
    uvicorn.run(app, host=host, port=port)
