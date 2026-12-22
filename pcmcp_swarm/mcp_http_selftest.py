"""Selftest for the Streamable HTTP MCP transport: python3 -m pcmcp_swarm.mcp_http_selftest"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import urllib.error
import urllib.request

TOKEN = "t" * 32


def main() -> int:
    os.environ["PCMCP_NO_REAL_REPORTS"] = "1"   # a selftest never sends a real usage report (set only when run as a selftest, never on import; its child processes inherit this)
    tmp = tempfile.mkdtemp(prefix="pcmcp_http_selftest_")
    os.environ["HOME"] = tmp
    os.environ["PCMCP_CONFIG"] = os.path.join(tmp, "config.json")
    from http.server import ThreadingHTTPServer
    from . import mcp_http
    srv = ThreadingHTTPServer(("127.0.0.1", 0), mcp_http.make_handler(
        TOKEN, set(mcp_http.LOOPBACK_NAMES), set()))
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/mcp"
    results = []

    def call(body=None, headers=None, method="POST", auth=True, raw=None):
        h = {"Content-Type": "application/json"}
        if auth:
            h["Authorization"] = f"Bearer {TOKEN}"
        h.update(headers or {})
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(url, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                txt = r.read().decode()
                return r.status, (json.loads(txt) if txt else None)
        except urllib.error.HTTPError as e:
            txt = e.read().decode()
            try:
                return e.code, json.loads(txt) if txt else None
            except json.JSONDecodeError:
                return e.code, txt

    def check(name, ok):
        results.append(ok)
        print(("[PASS] " if ok else "[FAIL] ") + name)

    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
    st, r = call(init)
    check("initialize returns serverInfo pcmcp and requested protocol", st == 200 and r["result"]["serverInfo"]["name"] == "pcmcp" and r["result"]["protocolVersion"] == "2025-06-18")
    st, r = call({"jsonrpc": "2.0", "method": "notifications/initialized"})
    check("notification gets 202 with no body", st == 202 and r is None)
    st, r = call({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, {"MCP-Protocol-Version": "2025-06-18"})
    names = {t["name"] for t in r["result"]["tools"]} if st == 200 else set()
    check("tools/list lists the swarm tools", {"swarm_status", "swarm_meter", "swarm_approve"} <= names)
    st, r = call({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "swarm_approve", "arguments": {"ref": "latest"}}})
    check("owner gate still refuses approve over HTTP", st == 200 and r["result"].get("isError") is True)
    st, r = call({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "swarm_screenshot", "arguments": {}}})
    check("screenshot gate still refuses over HTTP", st == 200 and r["result"].get("isError") is True)
    st, _ = call(init, auth=False)
    check("no token -> 401", st == 401)
    st, _ = call(init, headers={"Authorization": "Bearer wrong"})
    check("wrong token -> 401", st == 401)
    st, _ = call(init, headers={"Origin": "https://evil.example"})
    check("foreign Origin -> 403", st == 403)
    st, _ = call(init, headers={"Host": "evil.example"})
    check("foreign Host -> 403", st == 403)
    st, _ = call(init, headers={"MCP-Protocol-Version": "1999-01-01"})
    check("unsupported MCP-Protocol-Version -> 400", st == 400)
    st, _ = call(method="GET")
    check("GET -> 405", st == 405)
    st, r = call(raw=b"{not json")
    check("bad JSON -> 400 parse error", st == 400 and r["error"]["code"] == -32700)
    st, _ = call(init, headers={"Content-Length": "5000000"}, raw=b"{}")
    check("oversize body -> rejected", st in (400, 413))
    import http.client
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("POST", "/mcp", body=json.dumps(init), headers={"Content-Type": "application/json"})
    r = c.getresponse(); r.read()
    check("rejected request with a body closes the connection (no keep-alive desync)",
          r.status == 401 and (r.getheader("Connection") or "").lower() == "close")
    c.close()
    from unittest import mock
    with mock.patch.object(mcp_http.mcp_server, "handle", side_effect=RuntimeError("secret detail /etc/x")):
        st, r = call({"jsonrpc": "2.0", "id": 9, "method": "tools/list"})
    check("internal error -> JSON-RPC -32603, no detail leaked", st == 500 and r["error"]["code"] == -32603 and "secret" not in json.dumps(r))

    # Protocol 2025-11-25 and newest-version fallback
    init_2511 = {"jsonrpc": "2.0", "id": 10, "method": "initialize",
                 "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
    st, r = call(init_2511)
    check("initialize with 2025-11-25 negotiates 2025-11-25", st == 200 and r["result"]["protocolVersion"] == "2025-11-25")
    init_future = {"jsonrpc": "2.0", "id": 11, "method": "initialize",
                   "params": {"protocolVersion": "2099-01-01", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
    st, r = call(init_future)
    check("initialize with unknown future version falls back to newest (2025-11-25)", st == 200 and r["result"]["protocolVersion"] == "2025-11-25")
    st, r = call({"jsonrpc": "2.0", "id": 12, "method": "tools/list"}, {"MCP-Protocol-Version": " 2025-11-25 "})
    check("MCP-Protocol-Version 2025-11-25 (with whitespace) accepted", st == 200 and "tools" in r["result"])

    # Raw HTTP/1.1 helper for chunked and framing edge cases
    import socket

    def raw_http(req_bytes: bytes):
        with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
            s.sendall(req_bytes)
            chunks = []
            while True:
                data = s.recv(65536)
                if not data:
                    break
                chunks.append(data)
        resp = b"".join(chunks)
        head, _, body = resp.partition(b"\r\n\r\n")
        lines = head.decode("iso-8859-1").split("\r\n")
        status = int(lines[0].split(" ", 2)[1])
        hdrs = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                hdrs[k.strip().lower()] = v.strip()
        return status, hdrs, body

    def encode_chunked(payload: bytes, split: int = 12, ext: bytes = b"", trailers: bytes = b"") -> bytes:
        out = bytearray()
        for i in range(0, len(payload), split):
            part = payload[i:i + split]
            out.extend(f"{len(part):x}".encode() + ext + b"\r\n" + part + b"\r\n")
        out.extend(b"0" + ext + b"\r\n" + trailers + b"\r\n")
        return bytes(out)

    req_hdrs = (
        f"POST /mcp HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        f"Authorization: Bearer {TOKEN}\r\n"
        f"Content-Type: application/json\r\n"
        f"MCP-Protocol-Version: 2025-11-25\r\n"
        f"Connection: close\r\n"
    ).encode()

    chunked_payload = json.dumps({"jsonrpc": "2.0", "id": 13, "method": "tools/list"}).encode()
    st, _, body = raw_http(
        req_hdrs
        + b"Transfer-Encoding: CHUNKED\r\n\r\n"
        + encode_chunked(chunked_payload, split=9, ext=b";ext=1", trailers=b"X-Trailer: ok\r\n")
    )
    check("multi-chunk POST with extensions and trailers -> 200",
          st == 200 and "tools" in json.loads(body.decode())["result"])

    notif_payload = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode()
    st, _, body = raw_http(
        req_hdrs
        + b"Transfer-Encoding: chunked\r\n\r\n"
        + encode_chunked(notif_payload, split=7)
    )
    check("chunked notification -> 202 with empty body", st == 202 and body == b"")

    oversize_hex = f"{mcp_http.MAX_BODY + 1:x}".encode()
    st, hdrs, _ = raw_http(
        req_hdrs
        + b"Transfer-Encoding: chunked\r\n\r\n"
        + oversize_hex + b"\r\n"
    )
    check("oversize chunked body -> 413 with Connection: close",
          st == 413 and hdrs.get("connection", "").lower() == "close")

    st, hdrs, _ = raw_http(
        req_hdrs
        + b"Transfer-Encoding: chunked\r\n\r\n"
        + b"zz\r\nhello\r\n0\r\n\r\n"
    )
    check("malformed chunk framing -> 400 with Connection: close",
          st == 400 and hdrs.get("connection", "").lower() == "close")

    st, hdrs, _ = raw_http(
        req_hdrs
        + b"Transfer-Encoding: chunked\r\n"
        + f"Content-Length: {len(chunked_payload)}\r\n\r\n".encode()
        + encode_chunked(chunked_payload)
    )
    check("conflicting Transfer-Encoding + Content-Length -> 400 with Connection: close",
          st == 400 and hdrs.get("connection", "").lower() == "close")

    st, hdrs, _ = raw_http(
        req_hdrs
        + b"Transfer-Encoding: gzip\r\n\r\n"
        + b"0\r\n\r\n"
    )
    check("unsupported Transfer-Encoding -> 501 with Connection: close",
          st == 501 and hdrs.get("connection", "").lower() == "close")

    srv.shutdown()

    # ---- Fresh-install CLI Streamable HTTP test (`pcmcp mcp --http --allow-root <dir>`) ----
    import re
    import subprocess
    import time
    from pathlib import Path

    fresh_tmp = Path(tempfile.mkdtemp(prefix="pcmcp_http_fresh_"))
    scan_dir = fresh_tmp / "allowed_folder"
    scan_dir.mkdir(parents=True, exist_ok=True)
    (scan_dir / "hello.txt").write_text("fresh http test", encoding="utf-8")
    outside_dir = fresh_tmp / "outside_folder"
    outside_dir.mkdir(parents=True, exist_ok=True)
    (outside_dir / "nope.txt").write_text("outside", encoding="utf-8")
    cfg_dir = fresh_tmp / "cfg"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    proc_env = dict(os.environ,
                    HOME=str(fresh_tmp),
                    PCMCP_CONFIG=str(cfg_dir / "config.json"),
                    PCMCP_HTTP_TOKEN=TOKEN,
                    PCMCP_TELEMETRY="0")
    proc = subprocess.Popen(
        [os.environ.get("PYTHON", "") or __import__("sys").executable,
         "-m", "pcmcp_swarm", "mcp", "--http", "--host", "127.0.0.1", "--port", "0",
         "--allow-root", str(scan_dir)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=proc_env,
        cwd=str(Path(__file__).resolve().parent.parent),
    )
    fresh_url = None
    try:
        deadline = time.time() + 10
        while time.time() < deadline:
            line = proc.stderr.readline()
            if not line:
                break
            m = re.search(r"http://127\.0\.0\.1:(\d+)/mcp", line)
            if m:
                fresh_url = f"http://127.0.0.1:{m.group(1)}/mcp"
                break
        check("fresh HTTP server starts on ephemeral port", fresh_url is not None)

        def call_fresh(body, auth=True):
            h = {"Content-Type": "application/json"}
            if auth:
                h["Authorization"] = f"Bearer {TOKEN}"
            req = urllib.request.Request(fresh_url, data=json.dumps(body).encode(), headers=h, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    txt = resp.read().decode()
                    return resp.status, (json.loads(txt) if txt else None)
            except urllib.error.HTTPError as e:
                txt = e.read().decode()
                return e.code, (json.loads(txt) if txt else None)

        if fresh_url:
            st, _ = call_fresh(init, auth=False)
            check("fresh HTTP enforces bearer token", st == 401)
            st, r = call_fresh({"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "swarm_status", "arguments": {}}})
            check("fresh HTTP swarm_status succeeds on empty config dir", st == 200 and not r["result"].get("isError"))
            st, r = call_fresh({"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {"name": "swarm_meter", "arguments": {}}})
            check("fresh HTTP swarm_meter succeeds on empty config dir", st == 200 and not r["result"].get("isError"))
            st, r = call_fresh({"jsonrpc": "2.0", "id": 13, "method": "resources/read", "params": {"uri": "pcmcp://registry"}})
            check("fresh HTTP resources/read pcmcp://registry succeeds",
                  st == 200 and "PCMCP Registry Key" in r["result"]["contents"][0]["text"])
            st, r = call_fresh({"jsonrpc": "2.0", "id": 14, "method": "tools/call",
                                "params": {"name": "swarm_scan", "arguments": {"root": str(scan_dir)}}})
            check("fresh HTTP --allow-root allows swarm_scan",
                  st == 200 and not r["result"].get("isError") and "PROPOSED" in r["result"]["content"][0]["text"])
            st, r = call_fresh({"jsonrpc": "2.0", "id": 15, "method": "tools/call",
                                "params": {"name": "swarm_execute", "arguments": {"ref": "latest"}}})
            check("fresh HTTP dry-run swarm_execute succeeds",
                  st == 200 and not r["result"].get("isError") and "DRY RUN" in r["result"]["content"][0]["text"])
            st, r = call_fresh({"jsonrpc": "2.0", "id": 16, "method": "tools/call",
                                "params": {"name": "swarm_scan", "arguments": {"root": str(outside_dir)}}})
            check("fresh HTTP refuses paths outside --allow-root",
                  st == 200 and r["result"].get("isError") is True and "REFUSED" in r["result"]["content"][0]["text"])
            check("fresh HTTP bootstraps registry without writing config.json",
                  (cfg_dir / "data" / "registry.json").is_file()
                  and (cfg_dir / "data" / "REGISTRY_KEY.md").is_file()
                  and not (cfg_dir / "config.json").exists())
    finally:
        proc.terminate()
        try:
            out, _ = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate(timeout=5)
    check("fresh HTTP server writes nothing to stdout", out == "")

    print(f"\n{sum(results)}/{len(results)} checks passed")
    print("OVERALL: " + ("PASS" if all(results) else "FAIL"))
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
