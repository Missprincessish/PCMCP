"""Use an existing MCP server as a data source (stdio).

The owner adds a connection that names: the command to start (argv list, never a shell), the one tool to
call, its arguments, and a mapping from numbers in the tool's JSON result to metric names.
Protocol boundary (what this client does and does not do): stdio transport only, newline-delimited JSON-RPC,
requests initialize, tools/list (follows nextCursor) and tools/call. It does NOT answer server-initiated requests
(sampling, roots, elicitation), does not support HTTP/SSE servers, OAuth-gated remote servers, progress/cancel or
resources/prompts. A server that needs those will fail with an error. Tested only against an in-repo fake server
that implements exactly that subset; no real third-party MCP server has been run through it.
Safety rules enforced here:
  * argv is run directly (no shell). Only PATH/HOME plus the env names the owner listed are passed.
  * secrets for the server come from secret_store references, never from the connection file.
  * the chosen tool must be marked readOnlyHint=true by the server, unless the owner explicitly set
    allow_unannotated on that connection.
  * only numbers are kept. Text in the result is discarded, never stored.
  * hard time and size limits; the process is always terminated.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time

from . import Connector, ConnectorError, make_sample, register

TIMEOUT_S = 30
MAX_LINE = 1_000_000

# Launch hints only. The owner still picks the tool and mapping; these are NOT verified against a live account.
PRESETS = {
    "google_ads": {
        "argv": ["google-ads-mcp"],
        "env_pass": ["GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CLOUD_PROJECT", "GOOGLE_ADS_LOGIN_CUSTOMER_ID"],
        "note": "Google's official Google Ads MCP server (pipx install google-ads-mcp). Uses the owner's own Google Cloud "
                "project and Application Default Credentials. Launch preset only: not run, and Google's current developer-token "
                "and API-policy terms have not been verified here; check the source page before use.",
        "source": "https://developers.google.com/google-ads/api/docs/developer-toolkit/mcp-server",
    },
}


def _walk(obj, path: str):
    cur = obj
    for part in path.split("."):
        if isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                raise ConnectorError(f"path {path!r}: bad list index {part!r}") from None
        elif isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            raise ConnectorError(f"path {path!r}: {part!r} not found")
    return cur


class _Rpc:
    def __init__(self, argv, env):
        try:
            self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      env=env, shell=False)
        except OSError as e:
            raise ConnectorError(f"could not start the MCP server: {type(e).__name__}") from None
        self.q: queue.Queue = queue.Queue()
        self.n = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            for line in self.p.stdout:
                if len(line) > MAX_LINE:
                    self.q.put({"_error": "line too large"})
                    return
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    self.q.put({"_error": f"non-object JSON-RPC message ({type(msg).__name__})"})
                    return
                self.q.put(msg)
        except (OSError, ValueError):
            pass
        self.q.put({"_eof": True})

    def _send(self, msg):
        self.p.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
        self.p.stdin.flush()

    def notify(self, method, params=None):
        self._send({"jsonrpc": "2.0", "method": method, **({"params": params} if params else {})})

    def call(self, method, params, deadline):
        self.n += 1
        rid = self.n
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise ConnectorError(f"MCP server timed out during {method}")
            try:
                m = self.q.get(timeout=left)
            except queue.Empty:
                raise ConnectorError(f"MCP server timed out during {method}") from None
            if not isinstance(m, dict):
                raise ConnectorError(f"MCP server sent non-object JSON-RPC message ({type(m).__name__})")
            if m.get("_eof"):
                raise ConnectorError("MCP server closed stdout unexpectedly")
            if m.get("_error"):
                raise ConnectorError(f"MCP server protocol error: {m['_error']}")
            if m.get("id") == rid:
                if "error" in m:
                    err = m["error"]
                    emsg = str(err.get("message", ""))[:120] if isinstance(err, dict) else str(err)[:120]
                    raise ConnectorError(f"MCP {method} error: {emsg}")
                result = m.get("result")
                if result is None:
                    return {}
                if not isinstance(result, dict):
                    raise ConnectorError(f"MCP {method} returned non-object result ({type(result).__name__})")
                return result

    def close(self):
        try:
            if self.p.stdin is not None:
                try:
                    self.p.stdin.close()
                except OSError:
                    pass
            try:
                self.p.terminate()
                self.p.wait(timeout=3)
            except (subprocess.TimeoutExpired, OSError):
                try:
                    self.p.kill()
                except (ProcessLookupError, OSError):
                    pass
                try:
                    self.p.wait(timeout=3)
                except (subprocess.TimeoutExpired, OSError):
                    pass
        finally:
            for pipe in (self.p.stdin, self.p.stdout, self.p.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass


@register
class McpServer(Connector):
    type_id = "mcp"
    title = "Any existing MCP server (stdio)"
    auth = "none"          # the server handles its own auth with credentials the owner supplies via env

    def metrics(self, conn):
        return [{"name": m["metric"], "unit": m.get("unit", ""), "kind": m.get("kind", "gauge"),
                 "description": f"number at {m['path']} in {conn['params'].get('tool')}"} for m in conn["params"].get("mappings", [])]

    def validate(self, params):
        a = params.get("argv")
        if not (isinstance(a, list) and a and all(isinstance(x, str) for x in a)):
            raise ConnectorError("params.argv must be a non-empty list of strings (the command to start)")
        if not params.get("tool"):
            raise ConnectorError("params.tool is required")
        if not params.get("mappings"):
            raise ConnectorError("params.mappings is required: [{metric, path, unit?, kind?}]")
        for m in params["mappings"]:
            make_sample("x", "mcp", m.get("metric", ""), 0, m.get("unit", ""), m.get("kind", "gauge"))
            if not m.get("path"):
                raise ConnectorError("each mapping needs a path")

    def collect(self, conn, selected, ctx):
        prm = conn["params"]
        env = {k: os.environ[k] for k in ("PATH", "HOME", "USERPROFILE", "SystemRoot") if k in os.environ}
        env.update({k: str(v) for k, v in (prm.get("env") or {}).items()})
        env.update({k: os.environ[k] for k in (prm.get("env_pass") or []) if k in os.environ})
        env.update(ctx.get("env_secrets") or {})
        deadline = time.monotonic() + TIMEOUT_S
        rpc = _Rpc(prm["argv"], env)
        try:
            rpc.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "pcmcp-analytics", "version": "1"}}, deadline)
            rpc.notify("notifications/initialized")
            tools, cursor = [], None
            for _ in range(20):                       # follow pagination (nextCursor)
                page = rpc.call("tools/list", {"cursor": cursor} if cursor else {}, deadline)
                page_tools = page.get("tools", [])
                if not isinstance(page_tools, list) or not all(isinstance(t, dict) for t in page_tools):
                    raise ConnectorError("MCP tools/list returned invalid 'tools' list")
                tools += page_tools
                cursor = page.get("nextCursor")
                if not cursor:
                    break
            tool = next((t for t in tools if t.get("name") == prm["tool"]), None)
            if not tool:
                raise ConnectorError(f"the server has no tool named {prm['tool']!r}")
            annotations = tool.get("annotations")
            if annotations is not None and not isinstance(annotations, dict):
                raise ConnectorError(f"MCP tool {prm['tool']!r} has invalid 'annotations'")
            if not (annotations or {}).get("readOnlyHint") and not prm.get("allow_unannotated"):
                raise ConnectorError("refused: that tool is not marked read-only by the server "
                                     "(set allow_unannotated on the connection only if you trust it)")
            res = rpc.call("tools/call", {"name": prm["tool"], "arguments": prm.get("arguments") or {}}, deadline)
        finally:
            rpc.close()
        if res.get("isError"):
            raise ConnectorError("the tool reported an error")
        data = res.get("structuredContent")
        if data is None:
            content = res.get("content")
            if content is not None:
                if not isinstance(content, list):
                    raise ConnectorError("MCP tool result 'content' must be a list")
                for c in content:
                    if not isinstance(c, dict):
                        raise ConnectorError("MCP tool result 'content' entries must be objects")
                    if c.get("type") == "text":
                        txt = c.get("text")
                        if not isinstance(txt, str):
                            raise ConnectorError("MCP tool result text content must have a string 'text' field")
                        try:
                            data = json.loads(txt)
                            break
                        except ValueError:
                            continue
        if data is None:
            raise ConnectorError("the tool result had no JSON data")
        out = []
        for m in prm["mappings"]:
            if m["metric"] not in selected:
                continue
            v = _walk(data, m["path"])
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ConnectorError(f"{m['metric']}: value at {m['path']} is not a number")
            out.append(make_sample(conn["id"], "mcp", m["metric"], v, m.get("unit", ""), m.get("kind", "gauge")))
        return out
