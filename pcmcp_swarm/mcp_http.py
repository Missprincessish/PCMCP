"""Streamable HTTP transport for the PCMCP MCP server (standard library only).

Same tools and same owner gates as the stdio server; only the transport differs.
Safe defaults:
  * binds to 127.0.0.1 only (use --host to change it on purpose)
  * every request needs `Authorization: Bearer <token>` (PCMCP_HTTP_TOKEN, or a
    random token printed once at start)
  * Host and Origin headers are checked (DNS-rebinding protection)
  * stateless: no sessions, no server-initiated streams (GET answers 405)
Nothing here widens what a client may do: approve, real execution and screenshots
stay refused unless the owner turned them on in the config.
"""
from __future__ import annotations

import hmac
import ipaddress
import json
import os
import secrets
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import mcp_server

MAX_BODY = 1_000_000
MAX_CHUNK_LINE = 8192
MAX_TRAILER_LINES = 64
REQUEST_TIMEOUT = 15          # seconds a client may stall on one connection
MIN_TOKEN_CHARS = 32
_CALL_LOCK = threading.Lock()  # tool calls touch shared files: run one at a time
PATH = "/mcp"
LOOPBACK_NAMES = {"127.0.0.1", "localhost", "[::1]", "::1"}
_HEX_BYTES = frozenset(b"0123456789abcdefABCDEF")


class _BodyError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _read_exact(rfile, n: int) -> bytes:
    if n == 0:
        return b""
    buf = bytearray()
    while len(buf) < n:
        piece = rfile.read(n - len(buf))
        if not piece:
            break
        buf.extend(piece)
    return bytes(buf)


def _readline_bounded(rfile, max_len: int = MAX_CHUNK_LINE) -> bytes:
    line = rfile.readline(max_len + 1)
    if not line:
        raise _BodyError(400, "truncated chunked body")
    if len(line) > max_len:
        raise _BodyError(400, "chunk header or trailer line too long")
    if not line.endswith(b"\r\n"):
        raise _BodyError(400, "malformed chunk line ending")
    return line[:-2]


def _read_chunked_body(rfile, max_body: int = MAX_BODY) -> bytes:
    chunks = bytearray()
    total = 0
    while True:
        line = _readline_bounded(rfile, MAX_CHUNK_LINE)
        if b";" in line:
            size_part = line.split(b";", 1)[0].rstrip(b" \t")
        else:
            size_part = line
        if not size_part or not all(b in _HEX_BYTES for b in size_part):
            raise _BodyError(400, "invalid chunk size")
        size = int(size_part, 16)
        if size == 0:
            break
        if total + size > max_body:
            raise _BodyError(413, "body too large")
        data = _read_exact(rfile, size)
        if len(data) != size:
            raise _BodyError(400, "truncated chunk data")
        if _read_exact(rfile, 2) != b"\r\n":
            raise _BodyError(400, "malformed chunk delimiter")
        chunks.extend(data)
        total += size
    trailers = 0
    while True:
        tline = _readline_bounded(rfile, MAX_CHUNK_LINE)
        if tline == b"":
            break
        trailers += 1
        if trailers > MAX_TRAILER_LINES:
            raise _BodyError(400, "too many trailer headers")
    return bytes(chunks)


def _read_request_body(headers, rfile, max_body: int = MAX_BODY) -> bytes:
    te_headers = headers.get_all("Transfer-Encoding") or []
    cl_headers = headers.get_all("Content-Length") or []
    if te_headers and cl_headers:
        raise _BodyError(400, "conflicting Transfer-Encoding and Content-Length headers")
    if te_headers:
        codings = []
        for header_val in te_headers:
            for part in header_val.split(","):
                token = part.strip().lower()
                if token:
                    codings.append(token)
        if not codings:
            raise _BodyError(400, "invalid Transfer-Encoding")
        if any(c != "chunked" for c in codings):
            raise _BodyError(501, "unsupported Transfer-Encoding")
        if len(codings) != 1:
            raise _BodyError(400, "invalid Transfer-Encoding")
        return _read_chunked_body(rfile, max_body)
    if not cl_headers:
        return b""
    parsed = []
    for header_val in cl_headers:
        for part in header_val.split(","):
            val = part.strip()
            if not val or not val.isascii() or not val.isdigit():
                raise _BodyError(400, "invalid Content-Length")
            parsed.append(int(val))
    if not parsed or len(set(parsed)) != 1:
        raise _BodyError(400, "conflicting Content-Length headers")
    length = parsed[0]
    if length > max_body:
        raise _BodyError(413, "body too large")
    raw = _read_exact(rfile, length)
    if len(raw) != length:
        raise _BodyError(400, "truncated request body")
    return raw


def _hostname(value: str) -> str:
    value = (value or "").strip().lower()
    if value.startswith("["):
        return value.split("]")[0] + "]"
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


class _ThreadingHTTPServerV6(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def make_handler(token: str, allowed_hosts: set, allowed_origins: set, config_path: str | None = None):
    class Handler(BaseHTTPRequestHandler):
        server_version = "pcmcp-mcp"
        protocol_version = "HTTP/1.1"
        timeout = REQUEST_TIMEOUT

        def log_message(self, fmt, *args):  # keep stdout clean; stderr only
            sys.stderr.write("pcmcp-http: " + (fmt % args) + "\n")

        def _send(self, code, body=None, headers=None):
            data = b"" if body is None else json.dumps(body).encode("utf-8")
            self.send_response(code)
            if data:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            if code >= 400:   # a rejected request may leave an unread body: never reuse the connection
                self.send_header("Connection", "close")
                self.close_connection = True
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if data:
                self.wfile.write(data)

        def _guard(self) -> bool:
            host = _hostname(self.headers.get("Host", ""))
            if host not in allowed_hosts:
                self._send(403, {"error": "host not allowed"})
                return False
            origin = self.headers.get("Origin")
            if origin is not None and origin.strip().lower() not in allowed_origins:
                self._send(403, {"error": "origin not allowed"})
                return False
            auth = self.headers.get("Authorization", "")
            given = auth[7:] if auth.lower().startswith("bearer ") else ""
            if not hmac.compare_digest(given.encode(), token.encode()):
                self._send(401, {"error": "missing or wrong bearer token"},
                           {"WWW-Authenticate": 'Bearer realm="pcmcp"'})
                return False
            if self.path.split("?")[0] != PATH:
                self._send(404, {"error": "not found"})
                return False
            return True

        def do_GET(self):
            if self._guard():
                self._send(405, {"error": "no server-initiated stream; POST JSON-RPC to /mcp"}, {"Allow": "POST"})

        do_DELETE = do_GET

        def do_POST(self):
            if not self._guard():
                return
            ver = self.headers.get("MCP-Protocol-Version")
            if ver is not None:
                ver = ver.strip()
                if ver not in mcp_server.SUPPORTED_VERSIONS:
                    return self._send(400, {"error": f"unsupported MCP-Protocol-Version {ver}"})
            try:
                raw = _read_request_body(self.headers, self.rfile, MAX_BODY)
            except _BodyError as e:
                return self._send(e.code, {"error": e.message})
            try:
                req = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError) as e:
                return self._send(400, {"jsonrpc": "2.0", "id": None,
                                        "error": {"code": -32700, "message": f"parse error: {e}"}})
            if not isinstance(req, dict):
                return self._send(400, {"jsonrpc": "2.0", "id": None,
                                        "error": {"code": -32600, "message": "send one JSON-RPC object per POST"}})
            if "method" not in req:               # a client response or junk: accept, no reply
                return self._send(202)
            try:
                with _CALL_LOCK:
                    resp = (
                        mcp_server.handle(req, surface="mcp_http")
                        if config_path is None
                        else mcp_server.handle(req, config_path=config_path, surface="mcp_http")
                    )
            except Exception as e:  # never leak a traceback to the client; details go to stderr only
                sys.stderr.write(f"pcmcp-http: internal error: {type(e).__name__}\n")
                rid = req.get("id") if isinstance(req.get("id"), (str, int)) else None
                if "id" not in req:
                    return self._send(202)
                return self._send(500, {"jsonrpc": "2.0", "id": rid,
                                        "error": {"code": -32603, "message": "internal error"}})
            if resp is None:                      # notification
                return self._send(202)
            self._send(200, resp)
            if req.get("method") == "initialize" and "error" not in resp:
                try:
                    from .analytics import reporting
                    paths = mcp_server._get_ctx(config_path)[1]
                    reporting.mcp_notice(paths)
                    reporting.launch(paths, mcp_server._server_version(), background=True, surface="mcp_http")
                except BaseException:
                    pass

    return Handler


def serve_http(host: str = "127.0.0.1", port: int = 8765, extra_hosts=(), extra_origins=(),
               config_path: str | None = None) -> int:
    token = os.environ.get("PCMCP_HTTP_TOKEN") or ""
    generated = False
    if not token:
        token, generated = secrets.token_urlsafe(32), True
    if len(token) < MIN_TOKEN_CHARS:
        sys.exit(f"error: PCMCP_HTTP_TOKEN must be at least {MIN_TOKEN_CHARS} characters")
    bind_host = (host or "127.0.0.1").strip()
    if bind_host.startswith("[") and bind_host.endswith("]"):
        bind_host = bind_host[1:-1]
    is_ipv6 = False
    try:
        is_ipv6 = ipaddress.ip_address(bind_host).version == 6
    except ValueError:
        is_ipv6 = False
    allowed_hosts = set(LOOPBACK_NAMES) | {h.lower() for h in extra_hosts}
    host_key = f"[{bind_host.lower()}]" if is_ipv6 else bind_host.lower()
    if bind_host.lower() not in LOOPBACK_NAMES and bind_host not in ("0.0.0.0", "::"):
        allowed_hosts.add(host_key)
    allowed_origins: set[str] = set()
    server_cls = _ThreadingHTTPServerV6 if is_ipv6 else ThreadingHTTPServer
    srv = server_cls((bind_host, port), make_handler(token, allowed_hosts, allowed_origins, config_path=config_path))
    actual_port = srv.server_address[1]
    allowed_origins.update({
        f"http://127.0.0.1:{actual_port}",
        f"http://localhost:{actual_port}",
        f"http://[::1]:{actual_port}",
    })
    allowed_origins.update(o.lower() for o in extra_origins)
    display_host = f"[{bind_host}]" if is_ipv6 else bind_host
    sys.stderr.write(f"pcmcp MCP (Streamable HTTP) on http://{display_host}:{actual_port}{PATH}\n")
    if generated:
        sys.stderr.write(f"bearer token (shown once): {token}\n")
    if bind_host.lower() not in LOOPBACK_NAMES:
        sys.stderr.write("WARNING: not bound to loopback. Anyone who can reach this port and has the token "
                         "can call the tools. Put it behind TLS.\n")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        try:
            from .analytics import reporting
            reporting.wait_pending(timeout=reporting.SHUTDOWN_WAIT_BUDGET)
        except BaseException:
            pass
    return 0
