"""AutoCua MCP Server: HTTP routes, authentication and start. The tools are in the modules beside this one."""

from __future__ import annotations

import argparse
import hmac
import os
import secrets

import uvicorn
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.requests import Request
from mcp.server.transport_security import TransportSecuritySettings

from . import __version__ as MCP_WRAPPER_VERSION
from . import agent_screen, android, apps, browser, desktop, elements, files, jobs, printing, resources, runs, shell_web, status  # noqa: F401  their tools
from . import transfer, user, windows  # noqa: F401
from . import gate
from .core import logger, mcp


@mcp.custom_route("/health", methods=["GET"])
async def health_check(_request: Request) -> Response:
    return JSONResponse(
        {
            "status": "ok",
            "server": "autocua-mcp",
            "version": MCP_WRAPPER_VERSION,
            "auth_required": os.environ.get("AUTOCUA_MCP_ALLOW_UNAUTH") != "1"
            and bool(os.environ.get("AUTOCUA_MCP_TOKEN")),
            "mcp_endpoint": "/mcp",
        }
    )


@mcp.custom_route("/", methods=["GET"])
async def root_info(_request: Request) -> Response:
    html = (
        "<!doctype html><html><body style='font-family:sans-serif;padding:24px;max-width:680px'>"
        "<h1>AutoCua MCP Server</h1>"
        "<p>Streamable HTTP MCP endpoint: <code>/mcp</code></p>"
        "<p>Health check: <a href='/health'><code>/health</code></a></p>"
        "<p>Authenticate requests to <code>/mcp</code> with <code>Authorization: Bearer &lt;AUTOCUA_MCP_TOKEN&gt;</code> "
        "or <code>X-API-Key: &lt;AUTOCUA_MCP_TOKEN&gt;</code>.</p>"
        "</body></html>"
    )
    return HTMLResponse(html)


class BearerAuthAndCorsMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, token: str | None, allow_unauth: bool = False):
        super().__init__(app)
        self._token = token or ""
        self._allow_unauth = allow_unauth

    def _add_cors(self, resp: Response) -> Response:
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Headers"] = (
            "Authorization, X-API-Key, Content-Type, Accept, Mcp-Session-Id, Mcp-Protocol-Version, Last-Event-ID"
        )
        resp.headers["Access-Control-Expose-Headers"] = "Mcp-Session-Id, Mcp-Protocol-Version"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
        return resp

    async def dispatch(self, request: Request, call_next):
        if request.method == "OPTIONS":
            return self._add_cors(Response(status_code=204))

        path = request.url.path
        if path in ("/health", "/") or self._allow_unauth or not self._token:
            resp = await call_next(request)
            return self._add_cors(resp)

        provided = ""
        auth_header = request.headers.get("authorization") or ""
        if auth_header.lower().startswith("bearer "):
            provided = auth_header[7:].strip()
        if not provided:
            provided = (request.headers.get("x-api-key") or "").strip()

        if not provided or not hmac.compare_digest(provided.encode("utf-8"), self._token.encode("utf-8")):
            return self._add_cors(
                JSONResponse(
                    {
                        "error": "unauthorized",
                        "message": "Provide Authorization: Bearer <AUTOCUA_MCP_TOKEN> or X-API-Key header.",
                    },
                    status_code=401,
                )
            )

        resp = await call_next(request)
        return self._add_cors(resp)


def create_http_app(host: str = "127.0.0.1", allow_unauth: bool = False, stateless: bool = True):
    token = (os.environ.get("AUTOCUA_MCP_TOKEN") or "").strip()
    if not allow_unauth and not token:
        token = secrets.token_urlsafe(32)
        os.environ["AUTOCUA_MCP_TOKEN"] = token
        logger.warning("AUTOCUA_MCP_TOKEN was not set; generated an ephemeral token for this run.")

    security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=stateless,
        transport_security=security,
        host=host,
    )
    app.add_middleware(
        BearerAuthAndCorsMiddleware,
        token=token,
        allow_unauth=allow_unauth,
    )
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the AutoCua MCP server.")
    parser.add_argument("--transport", choices=["streamable-http", "stdio"], default="streamable-http")
    parser.add_argument("--host", default=os.environ.get("AUTOCUA_MCP_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("AUTOCUA_MCP_PORT", "8765")))
    parser.add_argument("--stateful", action="store_true", help="Use stateful MCP HTTP sessions instead of stateless mode")
    parser.add_argument("--allow-unauth", action="store_true", help="Disable bearer token auth (not recommended with ngrok)")
    args = parser.parse_args()

    if args.allow_unauth:
        os.environ["AUTOCUA_MCP_ALLOW_UNAUTH"] = "1"

    gate.start()
    if args.transport == "stdio":
        logger.info("Starting AutoCua MCP server on stdio")
        mcp.run(transport="stdio")
        return

    files.start()
    allow_unauth = args.allow_unauth or os.environ.get("AUTOCUA_MCP_ALLOW_UNAUTH") == "1"
    app = create_http_app(host=args.host, allow_unauth=allow_unauth, stateless=not args.stateful)
    logger.info(
        "Starting AutoCua MCP Streamable HTTP server on http://%s:%d/mcp (auth=%s, stateless=%s)",
        args.host,
        args.port,
        "disabled" if allow_unauth else "bearer-token",
        not args.stateful,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
