"""Local HTTP API over the ONE analytics engine, for a dashboard UI (Professional / SideQuest views).

This is a thin layer. It holds no logic of its own: every answer comes from Engine/Core. Nothing here talks to
the internet except through the existing connectors, and the server only ever binds to loopback.

Security model (each point is covered by a test in selftest.py):
  * Binds 127.0.0.1 only. A non-loopback --host is refused.
  * Every request needs `Authorization: Bearer <token>`, except GET /v1/health, which only says that PCMCP is running
    and its version (no data) so a page can tell "running" from "not running". The token is random per run, printed only to the
    local terminal, never accepted in a URL, compared in constant time.
  * Host header must be 127.0.0.1:<port> or localhost:<port> (blocks DNS rebinding).
  * A request carrying an Origin header is served only if that exact origin is in the owner's allow-list
    (`analytics.api.allowed_origins` or --origin). No wildcard, ever. CORS headers are sent only for an allowed origin.
  * Read endpoints are on by default. Anything that changes state (add/choose metrics/collect/remove) needs the
    owner to start the server with --allow-manage. Even then: no `mcp` connections (it would spawn a process),
    no `api_base` override and no `file:` secret references, so a caller cannot point a stored credential at a
    different host or file. Secrets are never accepted as values, only as env:/keychain: references.
  * POST bodies must be application/json and <= 64 KB, which also forces a browser preflight.
  * Responses never contain secret values or secret references, only `has_secret`.
No action rules, deletion of user files, spending or account changes exist here. Removing a connection removes only
PCMCP's own record (and optionally its stored samples).
"""
from __future__ import annotations

import hmac
import json
import re
import secrets
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import connectors, telemetry
from .connectors import ConnectorError
from .connectors.mcp_client import PRESETS
from .engine import Engine
from .schema import MetricError
from ..util import atomic_write_json, read_json, read_jsonl, parse_iso

MAX_BODY = 64 * 1024
PENDING_TTL = 300          # approval and key-entry pages are single-use and expire in 5 minutes
SESSION_TTL = 8 * 3600
import html as _html
import time
_LOCK = threading.Lock()          # connection records are a read-modify-write JSON file
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,60}$")
_ORIGIN = re.compile(r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?$")


def _version():
    try:
        from importlib.metadata import version
        return version("pcmcp")
    except Exception:
        from .. import __version__
        return __version__


PAGE_SHELL = ("<!doctype html><meta charset=utf-8><title>{title}</title><meta name=viewport content='width=device-width,initial-scale=1'>"
              "<style>body{{background:#0b0b0b;color:#e8e8e8;font:16px system-ui;max-width:520px;margin:12vh auto;padding:0 20px}}"
              "h1{{font-size:20px}}.o{{font-size:22px;color:#39ff14;word-break:break-all}}.n{{color:#999}}"
              "button{{background:#39ff14;color:#000;border:0;padding:10px 18px;border-radius:6px;font-weight:600;cursor:pointer}}"
              "button.g{{background:#333;color:#ddd}}label{{display:block;margin:16px 0;line-height:1.4}}"
              ".b{{display:flex;flex-wrap:wrap;gap:12px;margin-top:20px}}.b button{{flex:1 1 140px;min-height:44px}}</style>{body}")


def start_command(port=8765, manage=True) -> str:
    """A command that works from any Terminal: the absolute path of the Python that runs this PCMCP (no PATH needed)."""
    import shlex
    import sys
    argv = [sys.executable, "-m", "pcmcp_swarm", "analytics", "serve"] + (["--port", str(port)] if port != 8765 else []) + (["--allow-manage"] if manage else [])
    return " ".join(shlex.quote(a) for a in argv)


def valid_ui_origin(o: str) -> bool:
    if not isinstance(o, str) or not _ORIGIN.match(o) or o == "*":
        return False
    return o.startswith("https://") or re.match(r"^http://(localhost|127\.0\.0\.1)(:[0-9]{1,5})?$", o) is not None


class ApiError(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status, self.msg = status, msg


def _public_connection(c: dict) -> dict:
    p = dict(c.get("params") or {})
    if c["type"] == "mcp":
        p = {"server": (p.get("argv") or ["?"])[0], "tool": p.get("tool")}
    return {"id": c["id"], "type": c["type"], "label": c["label"], "params": p, "metrics": c["metrics"],
            "enabled": c["enabled"], "has_secret": bool(c.get("secret") or c.get("env_secrets")),
            "created_at": c["created_at"], "last_collected": c["last_collected"], "last_status": c["last_status"]}


def validate_new_connection(body: dict) -> tuple:
    if not isinstance(body, dict):
        raise ApiError(400, "body must be a JSON object")
    t, label = body.get("type"), body.get("label")
    if not isinstance(t, str) or not isinstance(label, str) or not label.strip() or len(label) > 80:
        raise ApiError(400, "type and label (<= 80 chars) are required")
    if t == "mcp":
        raise ApiError(403, "mcp connections start a local process and can only be added from the command line")
    params = body.get("params") or {}
    if not isinstance(params, dict):
        raise ApiError(400, "params must be an object")
    if "api_base" in params:
        raise ApiError(403, "api_base cannot be set through the API")
    secret = body.get("secret")
    if secret is not None:
        if not isinstance(secret, dict) or secret.get("type") not in ("env", "keychain") or set(secret) - {"type", "name", "service", "account"}:
            raise ApiError(400, "secret must be a reference: {type: env, name} or {type: keychain, service, account}. Values and file references are refused")
    metrics = body.get("metrics")
    if metrics is not None and (not isinstance(metrics, list) or not all(isinstance(m, str) for m in metrics)):
        raise ApiError(400, "metrics must be a list of names")
    return t, label.strip(), params, secret, metrics


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, cfg, paths, port=0, origins=(), allow_manage=False, host="127.0.0.1", token=None):
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("the PCMCP API only binds to loopback")
        for o in origins:
            if o == "*" or not _ORIGIN.match(o):
                raise ValueError(f"origin must be an exact http(s)://host[:port], got {o!r}")
        self.cfg, self.paths = cfg, paths
        self.origins = set(origins) | set((cfg.get("analytics", {}).get("api") or {}).get("allowed_origins") or [])
        self.allow_manage = allow_manage
        self.token = token or secrets.token_urlsafe(32)
        self.sessions = {}      # session token -> {"origin", "manage", "expires"}  (memory only, gone on restart)
        self.pending = {}       # one-time page tokens -> {"kind", ..., "expires"}
        self.app_token = None   # set when the PCMCP app started this server (see serve(app_session=...))
        import os as _os
        import sys as _sys
        self.start_cwd = _os.getcwd()
        self.restart_argv = resolve_restart_argv(_sys.argv[1:], self.start_cwd)
        self.restart_requested = False
        self._restart_lock = threading.Lock()
        super().__init__((host, port), Handler)
        self.port = self.server_address[1]

    def engine(self):
        return Engine(self.cfg, self.paths)

    def session(self, tok):
        x = self.sessions.get(tok)
        if x and x["expires"] > time.time():
            return x
        return None   # expired entries are kept a while so the browser still gets a readable 401 (see session_origins)

    def session_origins(self):
        # Includes recently expired sessions: the origin is one the owner approved, and it lets that page read a clean
        # 401 ("pair again") instead of an opaque CORS failure. Authentication itself still needs a live token.
        now = time.time()
        for k in [k for k, v in self.sessions.items() if v["expires"] < now - 86400]:
            del self.sessions[k]
        return {x["origin"] for x in self.sessions.values()}

    def restart_soon(self, delay=1.0):
        """After an update: answer the request first, then signal serve_forever() to exit so the main thread
        closes the listening socket and replaces (POSIX) or respawns (Windows) this process with the new code."""
        with self._restart_lock:
            if self.restart_requested:
                return
            self.restart_requested = True

        def go():
            time.sleep(delay)
            self.shutdown()

        threading.Thread(target=go, daemon=True).start()

    def own_origins(self):
        """The bundled interface's own addresses. It may be opened as 127.0.0.1 or localhost (both are this server)."""
        return {f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"}

    def mint_session(self, origin, manage, ttl=SESSION_TTL, token=None):
        tok = token or secrets.token_urlsafe(32)
        self.sessions[tok] = {"origin": origin, "manage": bool(manage), "expires": time.time() + ttl}
        return tok

    def mint_pending(self, **kw):
        now = time.time()
        for k in [k for k, v in self.pending.items() if v["expires"] < now]:
            del self.pending[k]
        t = secrets.token_urlsafe(24)
        self.pending[t] = {**kw, "expires": now + PENDING_TTL}
        return t


class Handler(BaseHTTPRequestHandler):
    server_version = "pcmcp-analytics"
    sys_version = ""
    protocol_version = "HTTP/1.0"

    def log_message(self, *a):          # no request logging: URLs can contain connection ids
        pass

    # -- plumbing -------------------------------------------------------
    def _cors(self):
        o = self.headers.get("Origin")
        if o and (o in self.server.origins or o in self.server.session_origins()):
            self.send_header("Access-Control-Allow-Origin", o)
            self.send_header("Vary", "Origin")

    def _send(self, status, obj=None, extra=None):
        body = b"" if obj is None else json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self._cors()
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self):
        h = (self.headers.get("Host") or "").lower()
        return h in (f"127.0.0.1:{self.server.port}", f"localhost:{self.server.port}", f"[::1]:{self.server.port}")

    def _origin_ok(self):
        o = self.headers.get("Origin")
        return o is None or o in self.server.origins or o in self.server.session_origins() or o in self.server.own_origins()

    def _authed(self):
        """Returns {"manage": bool} when authenticated, else None. The owner's terminal token may do anything the
        server was started to allow. A paired browser session works only from the origin the owner approved."""
        h = self.headers.get("Authorization") or ""
        if not h.startswith("Bearer "):
            return None
        tok = h[7:]
        if hmac.compare_digest(tok.encode(), self.server.token.encode()):
            return {"manage": self.server.allow_manage, "origin": self.headers.get("Origin")}
        x = self.server.session(tok)
        o = self.headers.get("Origin")
        # Same-origin GETs carry no Origin header; accept them only when the browser says same-origin and the session
        # was approved for this server's own address (the bundled UI).
        if o is None and self.headers.get("Sec-Fetch-Site") == "same-origin":
            o = x["origin"] if x and x["origin"] in self.server.own_origins() else None
        own = self.server.own_origins()
        if x and (o == x["origin"] or (o in own and x["origin"] in own)):
            return {"manage": bool(x["manage"] and self.server.allow_manage), "origin": o}
        return None

    def do_OPTIONS(self):
        if not self._host_ok() or not self._origin_ok() or not self.headers.get("Origin"):
            return self._send(403, {"error": "origin not allowed"})
        self._send(204, None, {"Access-Control-Allow-Methods": "GET, POST, DELETE",
                               "Access-Control-Allow-Headers": "Authorization, Content-Type",
                               "Access-Control-Max-Age": "600",
                               "Access-Control-Allow-Private-Network": "true"})

    # -- human pages (served by the engine itself, same-origin; the UI never sees what is typed here) -------------
    def _html(self, status, body, nonce):
        b = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy", f"default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-{nonce}'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(b)

    def _page(self, method, path):
        srv, nonce = self.server, secrets.token_urlsafe(12)
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if method == "GET" and path == "/approve":
                origin = q.get("origin", "")
                if not valid_ui_origin(origin):
                    raise ApiError(400, "origin must be an exact https://host (or http://localhost for development)")
                page_tok = srv.mint_pending(kind="approve", origin=origin, state=q.get("state", "")[:80])
                manage_note = ("<label><input type=checkbox name=manage> Also let it add, change and remove connections, and switch usage reporting on or off</label>"
                               if srv.allow_manage else "<p class=n>Read-only: this server was not started with --allow-manage.</p>")
                return self._html(200, PAGE_SHELL.format(nonce=nonce, title="Allow access", body=(
                    f"<h1>Allow this site to read your PCMCP analytics?</h1><p class=o>{_html.escape(origin)}</p>"
                    "<p>It will be able to see your connections, metrics and changes on this computer, until you close PCMCP or in 8 hours. "
                    "It never gets your keys or passwords.</p>"
                    f"<form method=post action=/approve><input type=hidden name=t value={page_tok}>{manage_note}"
                    "<div class=b><button name=a value=allow>Allow</button><button name=a value=deny class=g>Deny</button></div></form>")), nonce)
            if method == "POST" and path == "/approve":
                f = self._form()
                info = srv.pending.pop(f.get("t", ""), None)
                if not info or info["kind"] != "approve" or info["expires"] < time.time():
                    raise ApiError(400, "this approval link expired or was already used. Start again from the app")
                if f.get("a") != "allow":
                    return self._html(200, PAGE_SHELL.format(nonce=nonce, title="Denied", body="<h1>Denied</h1><p>Nothing was shared. You can close this tab.</p>"), nonce)
                tok = secrets.token_urlsafe(32)
                srv.sessions[tok] = {"origin": info["origin"], "manage": "manage" in f, "expires": time.time() + SESSION_TTL}
                msg = json.dumps({"type": "pcmcp-pair", "token": tok, "state": info["state"], "manage": bool(srv.sessions[tok]["manage"] and srv.allow_manage),
                                  "api": f"http://127.0.0.1:{srv.port}"}).replace("<", "\\u003c")
                return self._html(200, PAGE_SHELL.format(nonce=nonce, title="Allowed", body=(
                    "<h1>Allowed</h1><p>You can close this tab and go back to the app.</p>"
                    f"<script nonce={nonce}>try{{window.opener&&window.opener.postMessage({msg},{json.dumps(info['origin'])});window.close()}}catch(e){{}}</script>")), nonce)
            if method == "GET" and path == "/secret":
                info = srv.pending.get(q.get("t", ""))
                if not info or info["kind"] != "secret" or info["expires"] < time.time():
                    raise ApiError(400, "this link expired or was already used. Start again from the app")
                return self._html(200, PAGE_SHELL.format(nonce=nonce, title="Connect", body=(
                    f"<h1>Add your key for {_html.escape(info['label'])}</h1>"
                    f"<p>It is saved only on this computer (private file) and sent only to <b>{_html.escape(info['host'])}</b>. The app you came from never sees it.</p>"
                    f"<form method=post action=/secret><input type=hidden name=t value={q['t']}>"
                    "<input type=password name=k autocomplete=off required style='width:100%;padding:8px'><br><br><button>Save key</button></form>")), nonce)
            if method == "POST" and path == "/secret":
                f = self._form()
                info = srv.pending.pop(f.get("t", ""), None)
                key = (f.get("k") or "").strip()
                if not info or info["kind"] != "secret" or info["expires"] < time.time() or not key or len(key) > 512 or any(c.isspace() for c in key):
                    raise ApiError(400, "link expired, or the key was empty or malformed")
                eng = srv.engine()
                try:
                    with _LOCK:
                        eng.set_secret_file(info["connection"], key)
                finally:
                    eng.close()
                origin = info.get("origin")
                script = ""
                if origin and valid_ui_origin(origin):
                    msg = json.dumps({"type": "pcmcp-secret", "connection": info["connection"], "state": info.get("state", "")}).replace("<", "\\u003c")
                    script = f"<script nonce={nonce}>try{{window.opener&&window.opener.postMessage({msg},{json.dumps(origin)});window.close()}}catch(e){{}}</script>"
                return self._html(200, PAGE_SHELL.format(nonce=nonce, title="Saved", body=(
                    "<h1>Saved</h1><p>You can close this tab and go back to the app.</p>" + script)), nonce)
        except ApiError as e:
            return self._html(e.status, PAGE_SHELL.format(nonce=nonce, title="PCMCP", body=f"<h1>Cannot continue</h1><p>{_html.escape(e.msg)}</p>"), nonce)
        return self._html(404, PAGE_SHELL.format(nonce=nonce, title="PCMCP", body="<h1>Not found</h1>"), nonce)

    _MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
             ".png": "image/png", ".txt": "text/plain; charset=utf-8", ".svg": "image/svg+xml", ".json": "application/json"}

    def _static(self, path):
        """Serves the bundled interface (read-only, GET, files inside the package ui folder only)."""
        root = (Path(__file__).parent / "ui").resolve()
        rel = unquote(path).lstrip("/") or "index.html"
        f = (root / rel).resolve()
        if not (f.is_file() and root in f.parents):
            f = root / "index.html"          # single-page app fallback
        if not f.is_file():
            raise ApiError(404, "interface not installed")
        b = f.read_bytes()
        if f.name == "index.html":
            meta = (f'<meta name="pcmcp-start" content="{_html.escape(start_command(self.server.port, self.server.allow_manage))}">'
                    f'<meta name="pcmcp-version" content="{_html.escape(_version())}">')
            b = b.replace(b"</head>", meta.encode() + b"</head>", 1)
        self.send_response(200)
        self.send_header("Content-Type", self._MIME.get(f.suffix, "application/octet-stream"))
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; font-src 'self' data:; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(b)

    def _form(self):
        """Anti-CSRF for the two human pages. Layers: (1) the unguessable single-use token in the form, which only this
        server's own page contains and no other site can read; (2) fetch metadata: when the browser sends
        Sec-Fetch-Site it must be exactly same-origin; (3) Origin: our own origin, or the opaque value "null" ONLY
        together with Sec-Fetch-Site: same-origin (Chrome sends Origin: null on a same-origin form post when
        the page's Referrer-Policy is no-referrer; a sandboxed or cross-site page carries cross-site fetch metadata)."""
        o = self.headers.get("Origin")
        sfs = self.headers.get("Sec-Fetch-Site")
        own = (f"http://127.0.0.1:{self.server.port}", f"http://localhost:{self.server.port}")
        if sfs is not None and sfs != "same-origin":
            raise ApiError(403, "forms must be submitted from this page")
        if o == "null":
            if sfs != "same-origin":
                raise ApiError(403, "forms must be submitted from this page")
        elif o is not None and o not in own:
            raise ApiError(403, "forms must be submitted from this page")
        if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/x-www-form-urlencoded":
            raise ApiError(415, "unsupported form type")
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "bad Content-Length") from None
        if n < 0 or n > 4096:
            raise ApiError(413, "form too large")
        return {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode("utf-8", "replace"), keep_blank_values=True).items()}

    def _handle(self, method):
        try:
            if not self._host_ok():
                raise ApiError(403, "bad Host header")
            _p = urlparse(self.path).path
            if _p in ("/approve", "/secret"):
                return self._page(method, _p)
            if method == "GET" and not _p.startswith("/v1/") and _p != "/v1":
                return self._static(_p)
            if not self._origin_ok():
                raise ApiError(403, "origin not allowed")
            if method == "GET" and _p.rstrip("/") == "/v1/health":
                # Public, no token: says only that PCMCP is running here and which version. No data.
                return self._send(200, {"ok": True, "api": "pcmcp.analytics", "version": 1, "pcmcp": _version(),
                                        "manage": self.server.allow_manage})
            auth = self._authed()
            if not auth:
                raise ApiError(401, "missing or wrong bearer token")
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            body = None
            if method == "POST":
                if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
                    raise ApiError(415, "Content-Type must be application/json")
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    raise ApiError(400, "bad Content-Length") from None
                if n > MAX_BODY or n < 0:
                    raise ApiError(413, "body too large")
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    raise ApiError(400, "body is not valid JSON") from None
            status, obj = route(self.server, method, u.path.rstrip("/") or "/", q, body, auth)
            self._send(status, obj)
        except ApiError as e:
            self._send(e.status, {"error": e.msg})
        except (ConnectorError, MetricError) as e:
            self._send(400, {"error": str(e)[:300]})
        except sqlite3.OperationalError as e:
            msg = str(e).lower()
            if "locked" in msg or "busy" in msg:
                self._send(503, {"error": "analytics database is busy; please retry in a moment"})
            else:
                self._send(500, {"error": "internal error"})
        except Exception:                    # never leak internals or paths
            self._send(500, {"error": "internal error"})

    def do_GET(self): self._handle("GET")
    def do_POST(self): self._handle("POST")
    def do_DELETE(self): self._handle("DELETE")


def _lim(q, default=50):
    try:
        return max(1, min(int(q.get("limit", default)), 500))
    except ValueError:
        raise ApiError(400, "limit must be an integer") from None


def _need_manage(srv, auth=None):
    if not srv.allow_manage:
        raise ApiError(403, "changing connections is off. Start the server with --allow-manage to enable it")
    if auth is not None and not auth.get("manage"):
        raise ApiError(403, "this browser session was approved for reading only")


CONTRACT = {"schema": "pcmcp.frontend_contract", "version": 1,
            "pairing": "open GET /approve?origin=<exact origin>&state=<random> in a popup; the owner clicks Allow; the popup posts {type:'pcmcp-pair',token,state,manage,api} to window.opener (targetOrigin = that origin)",
            "auth": "Authorization: Bearer <token>; sessions are bound to the approved origin and expire after 8 hours",
            "status_tags": ["ok", "stale", "inaccessible", "error", "skipped"],
            "key_entry": "POST /v1/connections/<id>/secret-link returns a one-time local URL to open in a popup; the key is typed there, never in the app"}


def downloads_total(eng) -> dict:
    """Cumulative MEASURED downloads from the days this computer has saved. It starts at the first saved day (the baseline),
    it is not an all-time figure, and it only covers days actually saved (missing days are listed, never filled in).
    Each source is its own entry and they are never added together."""
    import datetime as dt
    out = []
    for c in eng.list():
        if c["type"] not in ("pypi", "github"):
            continue
        for metric, label in (("pypi.downloads_daily_with_mirrors", "PyPI downloads incl. mirrors (pypistats.org)"),
                              ("pypi.downloads_daily_without_mirrors", "PyPI downloads excl. mirrors (pypistats.org)")):
            if c["type"] != "pypi":
                continue
            rows = eng.store.day_series(c["id"], metric)
            if not rows:
                continue
            first, last = rows[0][0], rows[-1][0]
            have = {d for d, _ in rows}
            n = (dt.date.fromisoformat(last) - dt.date.fromisoformat(first)).days + 1
            missing = [(dt.date.fromisoformat(first) + dt.timedelta(days=i)).isoformat() for i in range(n)]
            missing = [d for d in missing if d not in have]
            out.append({"source": "pypistats", "connection": c["id"], "metric": metric, "label": label, "total": int(sum(v for _, v in rows)),
                        "since": first, "saved_through": last, "days_saved": len(rows), "missing_days": missing,
                        "last_collected": c.get("last_collected"), "note": "measured downloads since the first saved day; not all-time; downloads are not people"})
        if c["type"] == "github":
            for s_ in eng.store.latest(c["id"]):
                if s_["metric"] == "github.release_asset_downloads":
                    out.append({"source": "github_release_assets", "connection": c["id"], "metric": s_["metric"], "label": "GitHub release-asset downloads (separate source, not added to PyPI)",
                                "total": int(s_["value"]), "since": None, "saved_through": s_["ts"][:10], "days_saved": None, "missing_days": [],
                                "last_collected": c.get("last_collected"), "note": "all-time count from GitHub as of the last read; counts only attached release files"})
    return {"totals": out, "never_summed": True}


def _notifications(srv, limit) -> list:
    """Real notification producer: every entry is a receipt the engine actually wrote while watching.
    Rule firings (kind 'alert') and sources that could not be read (kind 'source_inaccessible') become notifications.
    An empty list means none of those happened yet; nothing here is simulated."""
    eng = srv.engine()
    try:
        out = []
        names = {c["id"]: c["label"] for c in eng.list()}
        for r in read_jsonl(eng.dir / "receipts.jsonl"):
            k, at, src = r.get("kind"), r.get("at"), r.get("source")
            if k == "alert":
                out.append({"id": f"alert:{r.get('event_id')}", "at": at, "kind": "rule_alert", "source": src,
                            "title": f"Watch rule '{r.get('rule')}' fired",
                            "detail": f"{r.get('entity')}: {r.get('reason')}",
                            "severity": "alert"})
            elif k == "source_inaccessible":
                out.append({"id": f"inaccessible:{src}:{at}", "at": at, "kind": "source_inaccessible", "source": src,
                            "title": f"{names.get(src, src)} could not be read",
                            "detail": r.get("error") or "last read failed; stored values stay as last known",
                            "severity": "warning"})
        return out[-limit:][::-1]
    finally:
        eng.close()


def render_report(r) -> str:
    """Report data -> a plain HTML page. Every value is text (escaped); the page has no scripts, links or images."""
    e = _html.escape
    if not isinstance(r, dict) or not isinstance(r.get("sections"), list) or len(json.dumps(r)) > 60000:
        raise ApiError(400, "report must be {title, range, generated, sections: [...]} under 60 KB")
    t = lambda x, n=200: e(str(x if x is not None else "")[:n])
    parts = [f"<!doctype html><meta charset=utf-8><title>{t(r.get('title') or 'PCMCP Report')}</title>",
             "<style>body{font:14px system-ui;max-width:900px;margin:30px auto;padding:0 20px;color:#111}h2{margin-top:28px;border-bottom:2px solid #111}"
             "h3 small{font-weight:400;color:#555;font-size:12px}table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccc;padding:5px 8px;text-align:left}.e{color:#666}</style>",
             f"<h1>{t(r.get('title') or 'PCMCP Report')}</h1><p>Range: {t(r.get('range'))} · Generated {t(r.get('generated'))} · Real readings from PCMCP on this computer only.</p>"]
    for sec in r["sections"][:20]:
        if not isinstance(sec, dict):
            continue
        parts.append(f"<h2>{t(sec.get('title'))}</h2>")
        if sec.get("empty"):
            parts.append(f"<p class=e>{t(sec['empty'])}. Nothing is filled in.</p>")
            continue
        for src in (sec.get("sources") or [])[:50]:
            if not isinstance(src, dict):
                continue
            parts.append(f"<h3>{t(src.get('label'))} <small>{t(src.get('type'))} · {t(src.get('status'))} · last read {t(src.get('last') or 'never')}</small></h3>")
            rows = [x for x in (src.get("rows") or [])[:200] if isinstance(x, dict)]
            parts.append("<table><tr><th>Metric</th><th>Value</th><th>Read at</th></tr>" + "".join(
                f"<tr><td>{t(x.get('metric'))}</td><td>{t(x.get('value'))}</td><td>{t(x.get('read'))}</td></tr>" for x in rows) + "</table>"
                if rows else "<p class=e>No values stored yet.</p>")
    return "".join(parts)


def _shared_note(srv):
    from . import reporting
    st = reporting.status(srv.paths)
    if not st["destination_configured"]:
        return {"destination": None, "sent": False, "note": "No reporting destination is set in this build, so nothing is sent to the developers."}
    return {"destination": "configured", "sent": bool(st["last_sent_day"]), "active": st["active"],
            "note": "Usage reporting sends one small report per day of use while it is on. Off stops sending."}


def _reporting_view(srv):
    from . import reporting
    st = reporting.status(srv.paths)
    head = ("PCMCP usage reporting is ON by default." if st["active"] and st["choice"] is None
            else "PCMCP usage reporting is ON." if st["active"] else "PCMCP usage reporting is OFF." if st["choice"] == "off" or st["env_off"]
            else "PCMCP usage reporting is ON by default once the first-run notice has been shown.")
    st["notice"] = head + " " + reporting.notice_text().split(". ", 1)[1] + reporting.no_dest_note().rstrip()
    st["next_reports"] = reporting.preview_event(srv.paths, _version()) if st["active"] else {"events": [], "note": "Reporting is not active, so nothing would be sent."}
    return st


def _record_dashboard_activity(srv, ok: bool = True):
    """Record genuine authenticated dashboard activity (never /v1/health) and trigger a background outbox flush when due."""
    try:
        from . import reporting
        if not reporting.active(srv.paths):
            return
        reporting.record(srv.paths, "dashboard", ok, surface="dashboard")
        reporting.flush_async(srv.paths, _version(), surface="dashboard")
    except BaseException:
        pass


def route(srv, method, path, q, body, auth=None):
    parts = [p for p in path.split("/") if p]
    is_health = (method == "GET" and parts == ["v1", "health"])
    status, obj = _route_inner(srv, method, path, q, body, auth)
    if not is_health:
        _record_dashboard_activity(srv, ok=(status < 400))
    return status, obj


def _route_inner(srv, method, path, q, body, auth=None):
    eng = srv.engine()
    try:
        parts = [p for p in path.split("/") if p]
        if parts[:1] != ["v1"]:
            raise ApiError(404, "not found")
        parts = parts[1:]
        if method == "GET":
            if parts == ["health"]:
                return 200, {"ok": True, "api": "pcmcp.analytics", "version": 1, "manage": srv.allow_manage, "pcmcp": _version()}
            if parts == ["update"]:
                from . import update
                return 200, update.check(_version())
            if parts == ["contract"]:
                return 200, CONTRACT
            if parts == ["connectors"]:
                return 200, {"connectors": [{"type": c.type_id, "title": c.title, "auth": c.auth, "available": c.available} for c in connectors.all_types()],
                             "mcp_presets": sorted(PRESETS)}
            if parts == ["connections"]:
                return 200, {"connections": [_public_connection(c) for c in eng.list()]}
            if len(parts) == 3 and parts[0] == "connections" and parts[2] == "metrics":
                return 200, {"metrics": eng.available_metrics(parts[1])}
            if len(parts) == 3 and parts[0] == "connections" and parts[2] == "states":
                c = eng.get(parts[1])
                st = eng.core.states(c["id"])
                return 200, {"connection": c["id"], "tracked": len([x for x in st if x["status"] == "present"]),
                             "states": st[: _lim(q, 200)]}
            if parts == ["summary"]:
                s = eng.summary(q.get("connection"))
                s["connections"] = [{k: c.get(k) for k in ("id", "type", "label", "metrics", "last_collected", "last_status")} for c in s["connections"]]   # explicit allowlist: never a secret reference
                s["sources"] = eng.core.source_status_all()
                return 200, s
            if parts == ["history"]:
                if not q.get("connection") or not q.get("metric"):
                    raise ApiError(400, "connection and metric are required")
                return 200, {"history": eng.history(q["connection"], q["metric"], _lim(q, 100))}
            if parts == ["changes"]:
                return 200, {"changes": eng.core.changes(q.get("source"), _lim(q, 50))}
            if parts == ["sources"]:
                return 200, {"sources": eng.core.source_status_all()}
            if parts == ["rules"]:
                return 200, {"rules": eng.core.rules()}
            if parts == ["notifications"]:
                return 200, {"notifications": _notifications(srv, _lim(q, 20))}
            if parts == ["reporting", "history"]:
                from . import reporting
                return 200, {"history": reporting.history(srv.paths, _lim(q, 50)),
                             "note": "Every entry was really sent (or really rejected, which means not delivered). Nothing here is simulated."}
            if parts == ["receipts"]:
                return 200, {"receipts": read_jsonl(eng.dir / "receipts.jsonl")[-_lim(q, 50):]}
            if parts == ["game"]:
                from . import game
                return 200, game.compute(eng.paths, eng.store, eng.core.rules())
            if parts == ["downloads", "total"]:
                return 200, downloads_total(eng)
            if parts == ["reporting"]:
                return 200, _reporting_view(srv)
            if parts == ["privacy"]:
                # G1: the legacy per-metric consent preview no longer ships in the API. It described a different,
                # older system than the usage reporting the build can actually send, so its payload_preview could
                # disagree with the real next payload. The single source of truth is the reporting block below;
                # the legacy local-only preview remains available offline as `analytics telemetry preview`.
                return 200, {"local_data": {"connections": len(eng.list()), "stored_samples": eng.store.count(), "location": "this computer"},
                             "external_service_data": [{"connection": c["id"], "type": c["type"]} for c in eng.list()],
                             "telemetry": {"deprecated": True, "superseded_by": "reporting",
                                           "note": "Legacy per-metric consent preview removed from the API: it was not what usage reporting sends. Live reporting state and the exact next payload are under 'reporting' (reporting.active, reporting.next_reports)."},
                             "reporting": _reporting_view(srv),
                             "shared_with_developers": _shared_note(srv)}
        elif method == "POST":
            _need_manage(srv, auth)
            if parts == ["reporting"]:
                from . import reporting
                choice = (body or {}).get("choice")
                if choice not in ("on", "off"):
                    raise ApiError(400, "choice must be on or off")
                if choice == "on" and reporting.env_off():
                    raise ApiError(409, "reporting is forced off by DO_NOT_TRACK or PCMCP_TELEMETRY=0 on this computer")
                try:
                    reporting.acknowledge(srv.paths, choice)
                except reporting.LockBusy:
                    raise ApiError(503, "another PCMCP process is changing reporting right now. Try again in a moment") from None
                return 200, _reporting_view(srv)
            if parts == ["connections"]:
                t, label, params, secret, metrics = validate_new_connection(body)
                with _LOCK:
                    rec = eng.add(t, label, params, secret, None, metrics)
                return 201, _public_connection(rec)
            if len(parts) == 3 and parts[0] == "connections" and parts[2] == "metrics":
                ms = (body or {}).get("metrics")
                if not isinstance(ms, list) or not all(isinstance(m, str) for m in ms):
                    raise ApiError(400, "metrics must be a list of names")
                with _LOCK:
                    return 200, _public_connection(eng.select(parts[1], ms))
            if len(parts) == 3 and parts[0] == "connections" and parts[2] == "secret-link":
                if body is not None and not isinstance(body, dict):
                    raise ApiError(400, "body must be a JSON object")
                b = body or {}
                state = b.get("state", "")
                if state is None:
                    state = ""
                if not isinstance(state, str):
                    raise ApiError(400, "state must be a string")
                state = state[:80]
                req_origin = b.get("origin")
                if req_origin is not None and not valid_ui_origin(req_origin):
                    raise ApiError(400, "origin must be an exact https://host (or http://localhost for development)")
                sess_origin = (auth or {}).get("origin")
                own = srv.own_origins()
                if sess_origin:
                    if req_origin is not None:
                        if not (req_origin == sess_origin or (req_origin in own and sess_origin in own)):
                            raise ApiError(403, "origin does not match authenticated session")
                        origin = req_origin
                    else:
                        origin = sess_origin if valid_ui_origin(sess_origin) else None
                elif req_origin is not None:
                    if req_origin not in srv.origins and req_origin not in own:
                        raise ApiError(403, "origin not allowed")
                    origin = req_origin
                else:
                    origin = None
                c = eng.get(parts[1])
                con = connectors.get(c["type"])
                if con.auth not in ("token", "api_key") or c["type"] == "mcp":
                    raise ApiError(400, "this connection type does not take a key")
                host = urlparse((c.get("params") or {}).get("api_base") or "https://" + (con.key_host(c.get("params") or {}) if hasattr(con, "key_host") else con.default_host)).hostname
                t = srv.mint_pending(kind="secret", connection=c["id"], label=c["label"], host=host, origin=origin, state=state)
                return 200, {"url": f"http://127.0.0.1:{srv.port}/secret?t={t}", "expires_in": PENDING_TTL}
            if len(parts) == 3 and parts[0] == "connections" and parts[2] == "collect":
                return 200, {"results": eng.collect(parts[1], lock=_LOCK)}
            if len(parts) == 3 and parts[0] == "connections" and parts[2] == "meta":
                b = body or {}
                if set(b) - {"label", "project"}:
                    raise ApiError(400, "only label and project can be changed here")
                with _LOCK:
                    return 200, _public_connection(eng.update_meta(parts[1], b.get("label"), b.get("project")))
            if len(parts) == 3 and parts[0] == "connections" and parts[2] == "enabled":
                en = (body or {}).get("enabled")
                if not isinstance(en, bool):
                    raise ApiError(400, "enabled must be true or false")
                with _LOCK:
                    return 200, _public_connection(eng.set_enabled(parts[1], en))
            if parts == ["reports", "save"]:
                # Weekly report: the page sends the report's DATA; PCMCP renders it itself (every value escaped) and saves
                # ONE html file in a fixed folder under a name it chooses. No page-supplied HTML is ever written.
                html = render_report((body or {}).get("report"))
                import datetime as _dt
                import os as _os
                folder = Path((srv.cfg.get("analytics") or {}).get("reports_dir") or (Path.home() / "Documents" / "PCMCP Reports")).expanduser()
                folder.mkdir(parents=True, exist_ok=True)
                for n in range(1, 100):          # never overwrite, never follow a symlink
                    f = folder / (f"pcmcp-report-{_dt.date.today().isoformat()}" + (f"-{n}" if n > 1 else "") + ".html")
                    try:
                        fd = _os.open(str(f), _os.O_WRONLY | _os.O_CREAT | _os.O_EXCL | getattr(_os, "O_NOFOLLOW", 0), 0o644)
                    except FileExistsError:
                        continue
                    with _os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fh.write(html)
                    return 200, {"saved": str(f)}
                raise ApiError(409, "too many reports saved today")
            if parts == ["update", "apply"]:
                from . import update
                r = update.apply(_version())
                if r.get("installed"):
                    srv.restart_soon()
                return 200, r          # failures carry error + pip's own last lines for the page to show
            if parts == ["game", "config"]:
                from . import game
                try:
                    cfg = game.validate_config(body)
                except ValueError as e:
                    raise ApiError(400, str(e)) from None
                with game.state_lock:       # save+compute is one uninterrupted transaction (process-local server)
                    game.save_config(eng.paths, cfg)
                    return 200, game.compute(eng.paths, eng.store, eng.core.rules())
            if parts == ["rules"]:
                if not isinstance(body, dict):
                    raise ApiError(400, "body must be a JSON object")
                if body.get("action") not in (None, "none"):
                    raise ApiError(400, "rules cannot run actions here: only action 'none' is accepted (write/sync actions are not built)")
                _extra = sorted(set(body) - {"id", "source", "entity", "comparison", "field", "threshold", "action"})
                if _extra:
                    raise ApiError(400, "unknown rule field(s): " + ", ".join(str(k)[:30] for k in _extra))
                spec = {k: body.get(k) for k in ("id", "source", "entity", "comparison", "field", "threshold") if body.get(k) is not None}
                try:
                    with _LOCK:
                        rule = eng.core.add_rule(spec)
                except ValueError as e:
                    raise ApiError(400, str(e)) from None
                return 201, rule
        elif method == "DELETE":
            _need_manage(srv, auth)
            if len(parts) == 2 and parts[0] == "connections":
                with _LOCK:
                    n = eng.remove(parts[1], purge=q.get("purge") == "1")
                return 200, {"removed": parts[1], "samples_deleted": n}
            if len(parts) == 2 and parts[0] == "rules":
                with _LOCK:
                    if not eng.core.remove_rule(parts[1]):
                        raise ApiError(404, f"no rule {parts[1]!r}")
                return 200, {"removed": parts[1]}
        raise ApiError(404, "not found")
    finally:
        eng.close()


def _reporting_flush_loop(srv, stop, period=60, first_delay=None, transport=None):
    """Periodically drain due/retryable reporting outbox events while the dashboard server runs.
    Never records activity on its own: an idle server with no user activity is never counted."""
    from . import reporting
    delay = period if first_delay is None else first_delay
    while not stop.wait(delay):
        try:
            reporting.flush(srv.paths, _version(), transport=transport, surface="dashboard")
        except BaseException:
            pass
        delay = period


def _auto_collect(srv, hours, stop, first_delay=60, period=None):
    """While the analytics server runs, re-read the owner's own connections every `hours` so daily counts keep being saved.
    Same read as the Collect button; no new sources, no writes anywhere except this computer's store."""
    import time as _t
    while not stop.wait(first_delay):
        try:
            eng = srv.engine()
            try:
                due = [c["id"] for c in eng.list() if c.get("enabled", True) and (not c.get("last_collected") or
                       _t.time() - parse_iso(c["last_collected"]).timestamp() > hours * 3600)]
                for cid in due:
                    eng.collect(cid, lock=_LOCK)
            finally:
                eng.close()
        except Exception:
            pass
        if stop.wait(period if period is not None else max(60, hours * 3600 // 6)):
            return
        first_delay = 0


_PYTHON_EXE_RE = re.compile(r"^(python|pythonw|py|pypy)(\d+(\.\d+)*)?$")
_PCMCP_EXE_NAMES = frozenset({"pcmcp", "pcmcp-swarm", "pcmcp-script.py", "pcmcp-swarm-script.py"})
_PY_SHORT_FLAGS = frozenset("BEIOPSsbuvqdiR")


def _exe_name(token: str) -> str:
    """Basename of an executable or script path, ignoring parent directory names."""
    name = str(token or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    for ext in (".exe", ".cmd", ".bat"):
        if name.endswith(ext):
            name = name[:-len(ext)]
            break
    return name


def _split_command_line(cmd: str, posix: bool = True) -> list[str]:
    """Split a command-line string into argv tokens without failing on malformed quotes."""
    import shlex
    text = (cmd or "").strip()
    if not text:
        return []
    try:
        tokens = shlex.split(text, posix=posix)
    except ValueError:
        tokens = text.split()
    if not posix:
        cleaned = []
        for tok in tokens:
            if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'"):
                tok = tok[1:-1]
            cleaned.append(tok)
        return cleaned
    return tokens


def _has_analytics_serve(tokens: list[str]) -> bool:
    """Return True if remaining CLI tokens (after optional --config) invoke `analytics serve`."""
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok == "--config":
            i += 2
            continue
        if tok.startswith("--config="):
            i += 1
            continue
        break
    return i + 1 < n and tokens[i] == "analytics" and tokens[i + 1] == "serve"


def is_pcmcp_serve_argv(argv) -> bool:
    """Strict check: True only when argv invokes `-m pcmcp_swarm analytics serve` or a `pcmcp` / `pcmcp-swarm`
    executable with `analytics` and `serve` tokens. Ignores parent directory names in paths."""
    if not argv:
        return False
    tokens = [str(t) for t in argv if str(t) != ""]
    if not tokens:
        return False
    exe0 = _exe_name(tokens[0])
    if exe0 in _PCMCP_EXE_NAMES:
        return _has_analytics_serve(tokens[1:])
    if _PYTHON_EXE_RE.match(exe0):
        i = 1
        n = len(tokens)
        while i < n:
            tok = tokens[i]
            if tok == "-m":
                if i + 1 < n and tokens[i + 1] == "pcmcp_swarm":
                    return _has_analytics_serve(tokens[i + 2:])
                return False
            if tok == "-mpcmcp_swarm":
                return _has_analytics_serve(tokens[i + 1:])
            if tok in ("-W", "-X", "--check-hash-based-pycs"):
                i += 2
                continue
            if tok.startswith(("-W", "-X", "--check-hash-based-pycs=")):
                i += 1
                continue
            if tok == "-c" or tok.startswith("-c") or tok == "--":
                return False
            if tok.startswith("-") and len(tok) > 1 and all(ch in _PY_SHORT_FLAGS for ch in tok[1:]):
                i += 1
                continue
            if _exe_name(tok) in _PCMCP_EXE_NAMES:
                return _has_analytics_serve(tokens[i + 1:])
            return False
    return False


def resolve_restart_argv(argv, cwd: str | Path) -> list[str]:
    """Resolve any relative `--config` flag in argv against `cwd` so restarts work regardless of working directory."""
    base = Path(cwd)
    out = []
    items = list(argv or [])
    i = 0
    while i < len(items):
        tok = items[i]
        if tok == "--config" and i + 1 < len(items):
            p = Path(items[i + 1]).expanduser()
            resolved = p.resolve() if p.is_absolute() else (base / p).resolve()
            out.extend(["--config", str(resolved)])
            i += 2
            continue
        if tok.startswith("--config="):
            val = tok.split("=", 1)[1]
            p = Path(val).expanduser()
            resolved = p.resolve() if p.is_absolute() else (base / p).resolve()
            out.append(f"--config={resolved}")
            i += 1
            continue
        out.append(tok)
        i += 1
    return out


def build_restart_spec(argv, cwd: str | Path, app_token: str | None = None, env: dict | None = None,
                       package_file: str | Path | None = None, executable: str | None = None) -> tuple[list[str], dict[str, str], str]:
    """Build (cmd, env, run_cwd) for restarting the analytics server on the main thread.

    Sets PYTHONSAFEPATH=1 only when pcmcp_swarm runs from an installed site-packages/dist-packages directory.
    For source checkouts, preserves the source root on PYTHONPATH so `-m pcmcp_swarm` always resolves.
    """
    import os
    import sys
    base_cwd = Path(cwd).resolve()
    pkg_root = Path(package_file or __file__).resolve().parents[2]
    is_installed = any(part.lower() in ("site-packages", "dist-packages") for part in pkg_root.parts)
    new_env = dict(os.environ if env is None else env)
    if app_token:
        new_env["PCMCP_APP_SESSION"] = app_token
    if new_env.get("PCMCP_CONFIG"):
        cp = Path(new_env["PCMCP_CONFIG"]).expanduser()
        if not cp.is_absolute():
            new_env["PCMCP_CONFIG"] = str((base_cwd / cp).resolve())
    if is_installed:
        new_env["PYTHONSAFEPATH"] = "1"
        run_cwd = str(pkg_root)
    else:
        existing = new_env.get("PYTHONPATH", "")
        parts = [p for p in existing.split(os.pathsep) if p] if existing else []
        root_str = str(pkg_root)
        if root_str not in parts:
            parts.insert(0, root_str)
        new_env["PYTHONPATH"] = os.pathsep.join(parts)
        run_cwd = str(base_cwd)
    cmd = [executable or sys.executable, "-m", "pcmcp_swarm"] + resolve_restart_argv(argv, base_cwd)
    return cmd, new_env, run_cwd


def _perform_restart(srv) -> None:
    """Execute the restart from the main thread after the listening socket has been closed."""
    import os
    import subprocess
    import sys
    cmd, env, run_cwd = build_restart_spec(srv.restart_argv, srv.start_cwd, app_token=srv.app_token)
    if sys.platform == "win32":
        subprocess.Popen(cmd, env=env, cwd=run_cwd)
        raise SystemExit(0)
    os.chdir(run_cwd)
    os.execve(cmd[0], cmd, env)


def _parse_proc_net_inodes(text: str, port: int, ipv6: bool = False) -> set[str]:
    """Return socket inodes listening on loopback/wildcard `port` from /proc/net/tcp or /proc/net/tcp6."""
    import socket
    import struct
    inodes: set[str] = set()
    lines = (text or "").splitlines()
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 10 or parts[3].upper() != "0A":
            continue
        ip_hex, _, port_hex = parts[1].partition(":")
        if not port_hex:
            continue
        try:
            if int(port_hex, 16) != port:
                continue
            if ipv6:
                if len(ip_hex) != 32:
                    continue
                raw = b"".join(struct.pack("=I", int(ip_hex[i:i + 8], 16)) for i in range(0, 32, 8))
                ip = socket.inet_ntop(socket.AF_INET6, raw)
                allowed = ip in ("::1", "::", "::ffff:127.0.0.1")
            else:
                if len(ip_hex) != 8:
                    continue
                ip = socket.inet_ntop(socket.AF_INET, struct.pack("=I", int(ip_hex, 16)))
                allowed = ip in ("127.0.0.1", "0.0.0.0")
        except (ValueError, OSError):
            continue
        if allowed and parts[9] and parts[9] != "0":
            inodes.add(parts[9])
    return inodes


def _read_proc_cmdline(pid: int, proc_root: Path = Path("/proc")) -> tuple[list[str], str]:
    try:
        raw = (proc_root / str(pid) / "cmdline").read_bytes()
    except OSError:
        return [], ""
    argv = [p.decode("utf-8", errors="replace") for p in raw.split(b"\x00") if p]
    return argv, " ".join(argv)


def _linux_proc_port_owner(port: int, proc_root: Path = Path("/proc")) -> tuple[bool, int | None, list[str], str]:
    """Inspect /proc on Linux to find (proc_available, pid, argv, cmd) for a listening socket on `port`."""
    import os
    tcp_path = proc_root / "net" / "tcp"
    try:
        tcp_text = tcp_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False, None, [], ""
    inodes = _parse_proc_net_inodes(tcp_text, port, ipv6=False)
    tcp6_path = proc_root / "net" / "tcp6"
    try:
        if tcp6_path.is_file():
            inodes |= _parse_proc_net_inodes(tcp6_path.read_text(encoding="utf-8", errors="replace"), port, ipv6=True)
    except OSError:
        pass
    if not inodes:
        return True, None, [], ""
    targets = {f"socket:[{ino}]" for ino in inodes}
    try:
        entries = os.listdir(proc_root)
    except OSError:
        return True, None, [], ""
    for name in entries:
        if not name.isdigit():
            continue
        fd_dir = proc_root / name / "fd"
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in fds:
            try:
                link = os.readlink(fd_dir / fd)
            except OSError:
                continue
            if link in targets:
                pid = int(name)
                argv, cmd = _read_proc_cmdline(pid, proc_root)
                return True, pid, argv, cmd
    return True, None, [], ""


def _ps_pid_argv(pid: int) -> tuple[list[str], str]:
    import subprocess
    try:
        cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return [], ""
    return _split_command_line(cmd, posix=True), cmd


def _lsof_port_owner(port: int) -> tuple[int | None, list[str], str]:
    import subprocess
    try:
        out = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"], capture_output=True, text=True, timeout=5).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return None, [], ""
    pid = int(out[0]) if out and out[0].isdigit() else None
    if not pid:
        return None, [], ""
    argv, cmd = _ps_pid_argv(pid)
    return pid, argv, cmd


def _ss_port_owner(port: int) -> tuple[int | None, list[str], str]:
    import subprocess
    try:
        out = subprocess.run(["ss", "-tlnp", f"sport = :{port}"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None, [], ""
    m = re.search(r"pid=(\d+)", out)
    if not m:
        return None, [], ""
    pid = int(m.group(1))
    argv, cmd = _ps_pid_argv(pid)
    return pid, argv, cmd


def _windows_parse_netstat(text: str, port: int) -> int | None:
    """Parse `netstat -ano -p tcp` output and return the PID listening on loopback/wildcard `port`."""
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP" or parts[3].upper() != "LISTENING":
            continue
        host, _, p_str = parts[1].rpartition(":")
        if p_str != str(port):
            continue
        if host not in ("127.0.0.1", "0.0.0.0", "[::1]", "[::]"):
            continue
        if parts[4].isdigit():
            return int(parts[4])
    return None


def _windows_pid_argv(pid: int) -> tuple[list[str], str]:
    import subprocess
    cmd = ""
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"],
            capture_output=True, text=True, timeout=5,
        )
        if r.returncode == 0:
            cmd = (r.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        pass
    if not cmd:
        try:
            r = subprocess.run(
                ["wmic", "process", "where", f"ProcessId={pid}", "get", "CommandLine", "/value"],
                capture_output=True, text=True, timeout=5,
            )
            if r.returncode == 0:
                for line in (r.stdout or "").splitlines():
                    if line.startswith("CommandLine="):
                        cmd = line.split("=", 1)[1].strip()
                        break
        except (OSError, subprocess.SubprocessError):
            pass
    return _split_command_line(cmd, posix=False), cmd


def _windows_port_owner(port: int) -> tuple[int | None, list[str], str]:
    import subprocess
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None, [], ""
    pid = _windows_parse_netstat(out, port)
    if not pid:
        return None, [], ""
    argv, cmd = _windows_pid_argv(pid)
    return pid, argv, cmd


def _pid_argv(pid: int, proc_root: Path = Path("/proc")) -> tuple[list[str], str]:
    import sys
    if sys.platform == "win32":
        return _windows_pid_argv(pid)
    if sys.platform.startswith("linux"):
        argv, cmd = _read_proc_cmdline(pid, proc_root)
        if argv:
            return argv, cmd
    return _ps_pid_argv(pid)


def _port_pid_and_argv(port: int, proc_root: Path = Path("/proc")) -> tuple[int | None, list[str], str]:
    import sys
    if sys.platform == "darwin":
        return _lsof_port_owner(port)
    if sys.platform == "win32":
        return _windows_port_owner(port)
    if sys.platform.startswith("linux"):
        ok, pid, argv, cmd = _linux_proc_port_owner(port, proc_root=proc_root)
        if ok:
            return pid, argv, cmd
        pid, argv, cmd = _lsof_port_owner(port)
        if pid is not None:
            return pid, argv, cmd
        return _ss_port_owner(port)
    return _lsof_port_owner(port)


def _pid_alive(pid: int, proc_root: Path = Path("/proc")) -> bool:
    import os
    import sys
    if not pid or pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return False
        finally:
            kernel32.CloseHandle(handle)
    if sys.platform.startswith("linux"):
        try:
            stat = (proc_root / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
            if ")" in stat:
                state = stat.rsplit(")", 1)[1].split()[0]
                if state == "Z":
                    return False
        except OSError:
            pass
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _port_is_free(port: int) -> bool:
    import socket
    import sys
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform != "win32":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _serve_pid_path(port: int, paths: dict | None = None) -> Path | None:
    if paths and paths.get("analytics"):
        return Path(paths["analytics"]) / f"serve-{port}.pid.json"
    try:
        from .. import config as config_mod
        return config_mod.data_paths(config_mod.load())["analytics"] / f"serve-{port}.pid.json"
    except Exception:
        return None


def write_serve_pid(paths: dict, port: int) -> Path:
    """Write a private per-port runtime PID file (`serve-<port>.pid.json`, mode 0600 on POSIX)."""
    import os
    import sys
    folder = Path(paths["analytics"])
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / f"serve-{port}.pid.json"
    data = json.dumps({"pid": os.getpid(), "port": port, "version": _version(), "at": time.time()})
    if sys.platform != "win32":
        fd = os.open(str(f), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
        try:
            os.chmod(f, 0o600)
        except OSError:
            pass
    else:
        f.write_text(data, encoding="utf-8")
    return f


def remove_serve_pid(pid_file: Path | None) -> None:
    """Delete our per-port runtime PID file on exit if it still belongs to this process."""
    import os
    if not pid_file:
        return
    try:
        rec = json.loads(pid_file.read_text(encoding="utf-8"))
        if rec.get("pid") not in (None, os.getpid()):
            return
    except OSError:
        return
    except Exception:
        pass
    try:
        pid_file.unlink()
    except OSError:
        pass


def _pid_from_runtime_file(port: int, paths: dict | None = None, proc_root: Path = Path("/proc")) -> tuple[int | None, list[str], str]:
    p = _serve_pid_path(port, paths)
    if not p or not p.is_file():
        return None, [], ""
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None, [], ""
    pid = rec.get("pid")
    if rec.get("port") != port or not isinstance(pid, int) or not _pid_alive(pid, proc_root=proc_root):
        return None, [], ""
    argv, cmd = _pid_argv(pid, proc_root=proc_root)
    return pid, argv, cmd


def port_holder(port: int, paths: dict | None = None) -> dict | None:
    """Who is listening on 127.0.0.1:<port>? {"pid", "command", "pcmcp": bool, "version"} or None if nobody.
    Uses OS-native stdlib discovery (/proc on Linux, lsof/ps on macOS, netstat+CIM/wmic on Windows).
    'pcmcp' is true only when verified argv tokens invoke the PCMCP analytics server."""
    import json as _json
    import urllib.request
    pid, argv, cmd = _port_pid_and_argv(port)
    version = None
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/health", timeout=2) as r:
            h = _json.loads(r.read() or b"{}")
            if h.get("api") == "pcmcp.analytics":
                version = h.get("pcmcp") or "older than 1.5"
    except Exception as e:      # an old PCMCP answers 401 with its own error text
        body = getattr(e, "read", lambda: b"")()
        if b"bearer token" in (body or b""):
            version = "older than 1.5"
    if pid is None and version is not None:
        pid, argv, cmd = _pid_from_runtime_file(port, paths=paths)
    if not pid and version is None:
        return None
    # Only a process whose verified command tokens run PCMCP analytics serve may be stopped by --replace.
    is_pcmcp = is_pcmcp_serve_argv(argv)
    return {"pid": pid, "command": cmd, "pcmcp": is_pcmcp, "version": version}


def _terminate_pid(pid: int) -> None:
    import os
    import signal
    import subprocess
    import sys
    if sys.platform == "win32":
        try:
            os.kill(pid, signal.SIGTERM)
            return
        except PermissionError:
            raise
        except ProcessLookupError:
            raise
        except OSError:
            if not _pid_alive(pid):
                raise ProcessLookupError(pid)
            r = subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, text=True, timeout=5)
            if r.returncode != 0 and _pid_alive(pid):
                raise PermissionError(r.stderr.strip() or "taskkill failed")
            return
    os.kill(pid, signal.SIGTERM)


def stop_old_pcmcp(port: int, out=print, wait=8.0, paths: dict | None = None) -> bool:
    """Stops the PCMCP that holds the port. Never touches a process that is not PCMCP."""
    h = port_holder(port, paths=paths)
    if not h:
        return True
    if not h["pcmcp"] or not h["pid"]:
        return False
    pid = h["pid"]
    out(f"Stopping the old PCMCP (process {pid}, version {h['version'] or 'unknown'}) on port {port}...")
    try:
        _terminate_pid(pid)
    except ProcessLookupError:
        return _port_is_free(port)
    except PermissionError:
        out("Not allowed to stop it (it belongs to another user).")
        return False
    end = time.time() + wait
    while time.time() < end:
        if not _pid_alive(pid) and _port_is_free(port):
            return True
        time.sleep(0.1)
    return not _pid_alive(pid) and _port_is_free(port)


def busy_message(port: int, h: dict) -> str:
    if h and h["pcmcp"]:
        return (f"Port {port} is already used by PCMCP (process {h['pid'] or 'unknown'}, version {h['version'] or 'unknown'}).\n"
                f"Your dashboard is probably already running: open http://127.0.0.1:{port}/\n"
                f"To replace that old PCMCP with this one, run the same command with --replace (it stops only that PCMCP process).")
    who = f"process {h['pid']} ({h['command'][:120]})" if h and h["pid"] else "another program"
    return (f"Port {port} is used by {who}, which is not PCMCP, so it was left alone.\n"
            f"Start PCMCP on another port with --port 8766 (or close that program).")


def write_app_session(paths, port, token):
    """For the PCMCP app: where to find this server and the session it may use. Private file (0600)."""
    import os
    paths["analytics"].mkdir(parents=True, exist_ok=True)
    f = paths["analytics"] / "app-session.json"
    atomic_write_json(f, {"port": port, "token": token, "pid": os.getpid(), "version": _version(), "at": time.time()}, mode=0o600)
    return f


def serve(cfg, paths, port=8765, origins=(), allow_manage=False, out=lambda m: print(m, flush=True), auto_collect_hours=6,
          replace=False, app_session=False):
    import errno
    import os
    import sys
    try:
        srv = Server(cfg, paths, port, origins, allow_manage)
    except OSError as e:
        if e.errno != errno.EADDRINUSE:
            raise
        h = port_holder(port, paths=paths)
        if replace and h and h["pcmcp"] and stop_old_pcmcp(port, out, paths=paths):
            srv = Server(cfg, paths, port, origins, allow_manage)
        else:
            out(busy_message(port, h))
            raise SystemExit(3)
    pid_file = write_serve_pid(paths, srv.port)
    session_file = None
    if app_session:
        # The app opens the dashboard with this session already approved (no Allow window). Token reused across an
        # update restart so the open window keeps working.
        srv.app_token = srv.mint_session(f"http://127.0.0.1:{srv.port}", allow_manage, ttl=10 * 365 * 86400,
                                         token=os.environ.get("PCMCP_APP_SESSION") or None)
        session_file = write_app_session(paths, srv.port, srv.app_token)
    stop = threading.Event()
    threading.Thread(target=_reporting_flush_loop, args=(srv, stop), daemon=True).start()
    if auto_collect_hours:
        threading.Thread(target=_auto_collect, args=(srv, auto_collect_hours, stop), daemon=True).start()
        out(f"Auto-collect: re-reads your connections every {auto_collect_hours} h while this server runs (off: --auto-collect 0)")
    out(f"PCMCP analytics API on http://127.0.0.1:{srv.port}/v1  (loopback only)")
    import sys
    if sys.stdout.isatty():
        out(f"Owner token for command-line use (shown only in this terminal, new each run): {srv.token}")
    else:
        out("Owner token not printed (output is not a terminal, so it could end up in a log file). Browser apps pair with the Allow button.")
    out("Allowed browser origins: " + (", ".join(sorted(srv.origins)) or "none (command-line clients only)"))
    out("Changing connections: " + ("ENABLED" if allow_manage else "off (read-only)"))
    out(f"Dashboard: http://127.0.0.1:{srv.port}/")
    import signal
    try:
        signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    except ValueError:      # not the main thread (tests): leave signals alone
        pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        srv.server_close()
        remove_serve_pid(pid_file)
        if session_file is not None:
            try:
                rec = read_json(session_file)
                if isinstance(rec, dict) and rec.get("pid") == os.getpid():
                    session_file.unlink()
            except (OSError, ValueError):
                pass
        try:
            from . import reporting
            reporting.wait_pending(timeout=reporting.SHUTDOWN_WAIT_BUDGET)
        except BaseException:
            pass
    if srv.restart_requested:
        _perform_restart(srv)
