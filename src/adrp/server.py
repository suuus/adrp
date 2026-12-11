"""ADRP resolution service: Foundry hosted-agent contract plus MCP.

One read-only tool set is exposed three ways:

- `POST /invocations` and `GET /readiness` on port 8088, the Foundry hosted-agent contract;
- `POST /mcp`, MCP Streamable HTTP (JSON responses) for Copilot Studio, M365 Copilot and Foundry agents;
- stdio MCP for local GitHub Copilot.

Every call resolves the decision files on disk at request time, so answers are deterministic
for the same records, scope and moment. Nothing here writes governance state; each autonomy
answer and each `adrp_report` is recorded as telemetry (see `adrp.telemetry`).
"""

from __future__ import annotations

import hmac
import json
import os
import signal
import sys
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

PROTOCOL_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]
MAX_BODY = 1_048_576


@dataclass
class Tool:
    name: str
    description: str
    schema: dict[str, Any]
    handler: Callable[[dict[str, Any]], Any]
    read_only: bool = True


class ToolError(ValueError):
    """Raised for invalid tool arguments; reported to the caller, never as a crash."""


def mcp_result(payload: Any, *, error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
        "structuredContent": payload if isinstance(payload, dict) else {"result": payload},
        "isError": error,
    }


def call_tool(tools: dict[str, Tool], name: str, arguments: Any) -> tuple[Any, bool]:
    tool = tools.get(name)
    if tool is None:
        return {"error": f"unknown tool {name}"}, True
    if not isinstance(arguments, dict):
        return {"error": "arguments must be an object"}, True
    missing = [key for key in tool.schema.get("required", []) if key not in arguments]
    if missing:
        return {"error": f"missing required arguments: {', '.join(missing)}"}, True
    try:
        return tool.handler(arguments), False
    except ToolError as exc:
        return {"error": str(exc)}, True
    except Exception as exc:  # governance errors are data for the caller
        return {"error": f"{type(exc).__name__}: {exc}"}, True


def handle_jsonrpc(tools: dict[str, Tool], message: Any, server_name: str, version: str) -> dict[str, Any] | None:
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or "method" not in message:
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    method = message["method"]
    identifier = message.get("id")
    if identifier is None:
        return None  # notifications, including notifications/initialized
    params = message.get("params") or {}
    if not isinstance(params, dict):
        return {"jsonrpc": "2.0", "id": identifier, "error": {"code": -32602, "message": "params must be an object"}}
    if method == "initialize":
        requested = params.get("protocolVersion")
        result: Any = {
            "protocolVersion": requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": server_name, "version": version},
            "instructions": (
                "Resolve ratified ADRP Intent. Outcomes are NEVER, ALWAYS_ASK, PROCEED or UNRESOLVED; "
                "never treat UNRESOLVED or ALWAYS_ASK as permission."
            ),
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "inputSchema": tool.schema,
                    "annotations": {"readOnlyHint": tool.read_only, "openWorldHint": False},
                }
                for tool in tools.values()
            ]
        }
    elif method == "tools/call":
        arguments = params.get("arguments") or {}
        if not isinstance(params.get("name"), str) or not isinstance(arguments, dict):
            return {"jsonrpc": "2.0", "id": identifier, "error": {"code": -32602, "message": "tools/call needs a name and object arguments"}}
        payload, error = call_tool(tools, params["name"], arguments)
        # Resolution errors make the answer untrustworthy, even when the tool itself ran.
        result = mcp_result(payload, error=error or (isinstance(payload, dict) and bool(payload.get("errors"))))
    else:
        return {"jsonrpc": "2.0", "id": identifier, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": identifier, "result": result}


def handle_messages(tools: dict[str, Tool], body: Any, server_name: str, version: str) -> Any:
    """Answer one JSON-RPC message or a batch; one bad message never takes the server down."""

    def one(message: Any) -> dict[str, Any] | None:
        try:
            return handle_jsonrpc(tools, message, server_name, version)
        except Exception as exc:  # defensive: report, keep serving
            identifier = message.get("id") if isinstance(message, dict) else None
            return {"jsonrpc": "2.0", "id": identifier, "error": {"code": -32603, "message": f"internal error: {type(exc).__name__}"}}

    if isinstance(body, list):
        if not body:
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "empty batch"}}
        return [reply for reply in (one(item) for item in body) if reply] or None
    return one(body)


def make_handler(
    tools: dict[str, Tool],
    server_name: str,
    version: str,
    api_key: str | None,
    ready: Callable[[], tuple[bool, str]] | None = None,
    check: Callable[..., dict[str, Any]] | None = None,
    acs: Any = None,
    routes: dict[str, tuple[str, str]] | None = None,
):
    from adrp import engines

    class Handler(BaseHTTPRequestHandler):
        server_version = f"{server_name}/{version}"
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            sys.stderr.write(f"{self.address_string()} {format % args}\n")

        def send(self, status: int, payload: Any | None = None, headers: dict[str, str] | None = None) -> None:
            raw = isinstance(payload, bytes)
            body = payload if raw else b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            if payload is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def authorised(self) -> bool:
            if not api_key:
                return True
            supplied = self.headers.get("x-api-key") or ""
            bearer = self.headers.get("Authorization", "")
            if bearer.startswith("Bearer "):
                supplied = supplied or bearer[7:]
            return hmac.compare_digest(supplied.encode(), api_key.encode())

        def read_json(self) -> Any:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError as exc:
                raise ToolError("Content-Length must be an integer") from exc
            if length <= 0 or length > MAX_BODY:
                raise ToolError("request body must be JSON up to 1 MiB")
            try:
                return json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ToolError("request body is not valid UTF-8 JSON") from exc

        def base_url(self) -> str:
            public = os.environ.get("ADRP_PUBLIC_URL")
            if public:
                return public.rstrip("/")
            scheme = "https" if self.headers.get("X-Forwarded-Proto", "").lower() == "https" else "http"
            return f"{scheme}://{self.headers.get('Host') or 'localhost'}"

        def do_GET(self) -> None:
            path = self.path.split("?")[0]
            if check and path == engines.AUTHZEN_DISCOVERY:
                self.send(200, engines.authzen_configuration(self.base_url()))
                return
            if acs and path.startswith("/v1/tenants/"):
                if not self.authorised():
                    self.send(401, {"error": "unauthorised"}, {"WWW-Authenticate": "Bearer"})
                    return
                try:
                    status, body, headers = acs.get(path, self.headers.get("If-None-Match"))
                except Exception as exc:  # unreadable records: no policy beats a wrong one
                    sys.stderr.write(f"acs policy failed: {exc}\n")
                    self.send(503, {"error": "policy unavailable"})
                    return
                self.send(status, body if status == 200 else ({"error": "not found"} if status == 404 else None), headers)
                return
            if self.path == "/liveness":
                self.send(200, {"status": "alive"})
            elif self.path in {"/readiness", "/health"}:
                ok, detail = ready() if ready else (True, "ready")
                self.send(200 if ok else 503, {"status": "ready" if ok else "not_ready", "detail": detail})
            elif self.path == "/mcp":
                self.send(405, {"error": "use POST for MCP"}, {"Allow": "POST"})
            else:
                self.send(404, {"error": "not found"})

        def do_POST(self) -> None:
            path = self.path.split("?")[0]
            authzen = check is not None and path in {engines.AUTHZEN_EVALUATION, engines.AUTHZEN_EVALUATIONS}
            if path not in {"/mcp", "/invocations"} and not authzen:
                self.close_connection = True  # the unread body must not become the next request
                self.send(404, {"error": "not found"})
                return
            if not self.authorised():
                self.close_connection = True
                self.send(401, {"error": "unauthorised"}, {"WWW-Authenticate": "Bearer"})
                return
            try:
                body = self.read_json()
            except ToolError as exc:
                self.close_connection = True
                self.send(400, {"error": str(exc)})
                return
            if authzen:
                request_id = self.headers.get("X-Request-ID")
                echo = {"X-Request-ID": request_id[:200]} if request_id else {}
                try:
                    self.send(200, engines.authzen(check, path, body, routes), echo)
                except engines.EngineError as exc:
                    self.send(400, {"error": str(exc)}, echo)
                except Exception as exc:
                    sys.stderr.write(f"authzen evaluation failed: {exc}\n")
                    self.send(500, {"error": "evaluation failed"}, echo)
                return
            if self.path.startswith("/mcp"):
                responses = handle_messages(tools, body, server_name, version)
                if not responses:
                    self.send(202)
                else:
                    self.send(200, responses)
                return
            self.send(*invoke(tools, body))

    return Handler


def invoke(tools: dict[str, Tool], body: Any) -> tuple[int, Any]:
    """Foundry Invocations protocol: {"operation": "<tool without prefix>", ...arguments}."""
    if not isinstance(body, dict):
        return 400, {"error": "invocation payload must be an object"}
    operation = body.get("operation")
    if operation in {None, "tools", "help"}:
        return 200, {
            "operations": {
                name.removeprefix("adrp_"): {"description": tool.description, "input": tool.schema}
                for name, tool in tools.items()
            },
            "example": {"operation": "autonomy", "scope": "production deployments", "action": "Deploy to EU"},
        }
    arguments = {key: value for key, value in body.items() if key != "operation"}
    payload, error = call_tool(tools, f"adrp_{operation}", arguments)
    return (400 if error else 200), payload


def serve_http(
    tools: dict[str, Tool],
    *,
    host: str,
    port: int,
    server_name: str,
    version: str,
    ready: Callable[[], tuple[bool, str]] | None = None,
    check: Callable[..., dict[str, Any]] | None = None,
    acs: Any = None,
    routes: dict[str, tuple[str, str]] | None = None,
) -> None:
    api_key = os.environ.get("ADRP_SERVE_API_KEY") or None
    server = ThreadingHTTPServer((host, port), make_handler(tools, server_name, version, api_key, ready, check, acs, routes))

    def stop(*_: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    routes = "/readiness, /invocations, /mcp" + (", /access/v1/evaluation(s)" if check else "") + (", /v1/tenants/.../policies/..." if acs else "")
    sys.stderr.write(f"{server_name} {version} listening on http://{host}:{port} ({routes})\n")
    if not api_key and host not in {"127.0.0.1", "localhost", "::1"}:
        sys.stderr.write(
            "warning: ADRP_SERVE_API_KEY is not set; /mcp, /invocations, AuthZEN and ACS routes accept any caller. "
            "Only expose this behind platform authentication (Foundry, Container Apps Easy Auth).\n"
        )
    try:
        server.serve_forever()
    finally:
        server.server_close()


def serve_stdio(tools: dict[str, Tool], *, server_name: str, version: str) -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            response: Any = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            response = handle_messages(tools, message, server_name, version)
        if response:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
