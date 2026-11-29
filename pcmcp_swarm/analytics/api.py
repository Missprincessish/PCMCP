"""Local HTTP API over the ONE analytics engine, for a dashboard UI (Professional / SideQuest views).

This is a thin layer. It holds no logic of its own: every answer comes from Engine/Core. Nothing here talks to
the internet except through the existing connectors, and the server only ever binds to loopback.

Security model (each point is covered by a test in selftest.py):
  * Binds 127.0.0.1 only. A non-loopback --host is refused.
  * Every request needs `Authorization: Bearer <token>`. The token is random per run, printed only to the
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
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import connectors, telemetry
from .connectors import ConnectorError
from .connectors.mcp_client import PRESETS
from .engine import Engine
from .schema import MetricError
from ..util import read_jsonl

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
        return "0.0"


PAGE_SHELL = ("<!doctype html><meta charset=utf-8><title>{title}</title><meta name=viewport content='width=device-width,initial-scale=1'>"
              "<style>body{{background:#0b0b0b;color:#e8e8e8;font:16px system-ui;max-width:520px;margin:12vh auto;padding:0 20px}}"
              "h1{{font-size:20px}}.o{{font-size:22px;color:#39ff14;word-break:break-all}}.n{{color:#999}}"
              "button{{background:#39ff14;color:#000;border:0;padding:10px 18px;border-radius:6px;font-weight:600;cursor:pointer}}"
              "button.g{{background:#333;color:#ddd}}label{{display:block;margin:16px 0;line-height:1.4}}"
              ".b{{display:flex;flex-wrap:wrap;gap:12px;margin-top:20px}}.b button{{flex:1 1 140px;min-height:44px}}</style>{body}")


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
        return o is None or o in self.server.origins or o in self.server.session_origins()

    def _authed(self):
        """Returns {"manage": bool} when authenticated, else None. The owner's terminal token may do anything the
        server was started to allow. A paired browser session works only from the origin the owner approved."""
        h = self.headers.get("Authorization") or ""
        if not h.startswith("Bearer "):
            return None
        tok = h[7:]
        if hmac.compare_digest(tok.encode(), self.server.token.encode()):
            return {"manage": self.server.allow_manage}
        x = self.server.session(tok)
        if x and self.headers.get("Origin") == x["origin"]:
            return {"manage": bool(x["manage"] and self.server.allow_manage)}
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
                manage_note = ("<label><input type=checkbox name=manage> Also let it add, change and remove connections</label>"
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
                return self._html(200, PAGE_SHELL.format(nonce=nonce, title="Saved", body="<h1>Saved</h1><p>You can close this tab and go back to the app.</p>"), nonce)
        except ApiError as e:
            return self._html(e.status, PAGE_SHELL.format(nonce=nonce, title="PCMCP", body=f"<h1>Cannot continue</h1><p>{_html.escape(e.msg)}</p>"), nonce)
        return self._html(404, PAGE_SHELL.format(nonce=nonce, title="PCMCP", body="<h1>Not found</h1>"), nonce)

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
            if not self._origin_ok():
                raise ApiError(403, "origin not allowed")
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


def route(srv, method, path, q, body, auth=None):
    eng = srv.engine()
    try:
        parts = [p for p in path.split("/") if p]
        if parts[:1] != ["v1"]:
            raise ApiError(404, "not found")
        parts = parts[1:]
        if method == "GET":
            if parts == ["health"]:
                return 200, {"ok": True, "api": "pcmcp.analytics", "version": 1, "manage": srv.allow_manage}
            if parts == ["contract"]:
                return 200, CONTRACT
            if parts == ["connectors"]:
                return 200, {"connectors": [{"type": c.type_id, "title": c.title, "auth": c.auth, "available": c.available} for c in connectors.all_types()],
                             "mcp_presets": sorted(PRESETS)}
            if parts == ["connections"]:
                return 200, {"connections": [_public_connection(c) for c in eng.list()]}
            if len(parts) == 3 and parts[0] == "connections" and parts[2] == "metrics":
                return 200, {"metrics": eng.available_metrics(parts[1])}
            if parts == ["summary"]:
                s = eng.summary(q.get("connection"))
                s["connections"] = [{k: v for k, v in c.items()} for c in s["connections"]]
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
            if parts == ["receipts"]:
                return 200, {"receipts": read_jsonl(eng.dir / "receipts.jsonl")[-_lim(q, 50):]}
            if parts == ["privacy"]:
                p = telemetry.preview(srv.cfg, srv.paths, eng, _version())
                return 200, {"local_data": {"connections": len(eng.list()), "stored_samples": eng.store.count(), "location": "this computer"},
                             "external_service_data": [{"connection": c["id"], "type": c["type"]} for c in eng.list()],
                             "telemetry": {"enabled": p["enabled"], "consent": p["consent"], "payload_preview": p["payload"]},
                             "shared_with_developers": {"destination": None, "sent": False,
                                                        "note": "This build has no telemetry sender. Nothing is shared with the developers."}}
        elif method == "POST":
            _need_manage(srv, auth)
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
                c = eng.get(parts[1])
                con = connectors.get(c["type"])
                if con.auth not in ("token", "api_key") or c["type"] == "mcp":
                    raise ApiError(400, "this connection type does not take a key")
                host = urlparse((c.get("params") or {}).get("api_base") or "https://" + con.default_host).hostname
                t = srv.mint_pending(kind="secret", connection=c["id"], label=c["label"], host=host)
                return 200, {"url": f"http://127.0.0.1:{srv.port}/secret?t={t}", "expires_in": PENDING_TTL}
            if len(parts) == 3 and parts[0] == "connections" and parts[2] == "collect":
                with _LOCK:
                    return 200, {"results": eng.collect(parts[1])}
        elif method == "DELETE":
            _need_manage(srv, auth)
            if len(parts) == 2 and parts[0] == "connections":
                with _LOCK:
                    n = eng.remove(parts[1], purge=q.get("purge") == "1")
                return 200, {"removed": parts[1], "samples_deleted": n}
        raise ApiError(404, "not found")
    finally:
        eng.close()


def serve(cfg, paths, port=8765, origins=(), allow_manage=False, out=lambda m: print(m, flush=True)):
    srv = Server(cfg, paths, port, origins, allow_manage)
    out(f"PCMCP analytics API on http://127.0.0.1:{srv.port}/v1  (loopback only)")
    import sys
    if sys.stdout.isatty():
        out(f"Owner token for command-line use (shown only in this terminal, new each run): {srv.token}")
    else:
        out("Owner token not printed (output is not a terminal, so it could end up in a log file). Browser apps pair with the Allow button.")
    out("Allowed browser origins: " + (", ".join(sorted(srv.origins)) or "none (command-line clients only)"))
    out("Changing connections: " + ("ENABLED" if allow_manage else "off (read-only)"))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
