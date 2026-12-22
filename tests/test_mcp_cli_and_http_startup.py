"""Regression tests for MCP --config forwarding, fresh-install read-only fallback, and dual-family HTTP startup."""
from __future__ import annotations

import http.client
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from pcmcp_swarm import mcp_http, mcp_server

REPO_ROOT = Path(__file__).resolve().parents[1]
TOKEN = "t" * 32


def _clean_env(home: Path, extra: dict | None = None) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("PCMCP_CONFIG", "PCMCP_HTTP_TOKEN")}
    env["HOME"] = str(home)
    env["DO_NOT_TRACK"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    if extra:
        env.update(extra)
    return env


def _ipv6_loopback_available() -> bool:
    s = None
    try:
        s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        s.bind(("::1", 0))
        return True
    except OSError:
        return False
    finally:
        if s is not None:
            s.close()


def _wait_http_startup(proc: subprocess.Popen, timeout: float = 10.0) -> tuple[str, int, str]:
    """Read stderr lines until the Streamable HTTP startup URL line is emitted."""
    deadline = time.monotonic() + timeout
    lines = []
    pat = re.compile(r"on http://(\[[^\]]+\]|[^:]+):(\d+)/mcp")
    assert proc.stderr is not None
    while time.monotonic() < deadline:
        line = proc.stderr.readline()
        if not line:
            if proc.poll() is not None:
                break
            time.sleep(0.02)
            continue
        lines.append(line)
        m = pat.search(line)
        if m:
            return m.group(1), int(m.group(2)), "".join(lines)
    raise AssertionError(f"HTTP server did not print startup URL within {timeout}s; stderr={''.join(lines)!r}")


def _post_json(host: str, port: int, body: dict, token: str = TOKEN, headers: dict | None = None):
    conn_host = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    host_header = f"{host}:{port}"
    h = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
        "Host": host_header,
    }
    if headers:
        h.update(headers)
    conn = http.client.HTTPConnection(conn_host, port, timeout=10)
    try:
        conn.request("POST", "/mcp", body=json.dumps(body).encode("utf-8"), headers=h)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        return resp.status, (json.loads(raw) if raw else None)
    finally:
        conn.close()


class McpConfigForwardingTests(unittest.TestCase):
    def test_stdio_cli_forwards_config_without_home_or_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            custom_data = root / "custom_data"
            custom_cfg = root / "custom.json"
            custom_cfg.write_text(json.dumps({
                "data_dir": str(custom_data),
                "fleet": {"A": 2, "B": 1, "C": 0, "E": 0, "S": 0},
            }), encoding="utf-8")

            reqs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "swarm_status", "arguments": {}}},
            ]
            stdin_data = "\n".join(json.dumps(r) for r in reqs) + "\n"
            proc = subprocess.run(
                [sys.executable, "-m", "pcmcp_swarm", "--config", str(custom_cfg), "mcp"],
                input=stdin_data,
                capture_output=True,
                text=True,
                cwd=str(REPO_ROOT),
                env=_clean_env(home),
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            replies = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
            by_id = {r["id"]: r for r in replies if "id" in r}
            status_res = by_id[2]["result"]
            self.assertFalse(status_res.get("isError"), msg=status_res)
            payload = json.loads(status_res["content"][0]["text"])
            self.assertEqual([b["bot"] for b in payload["bots"]], ["A", "A1", "B"])
            self.assertTrue((custom_data / "logs" / "mcp.jsonl").exists())
            self.assertFalse((home / ".pcmcp").exists())
            self.assertFalse((custom_data / "registry.json").exists())
            self.assertFalse((custom_data / "REGISTRY_KEY.md").exists())

    def test_http_cli_forwards_config_without_home_or_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            custom_data = root / "custom_data"
            custom_cfg = root / "custom.json"
            custom_cfg.write_text(json.dumps({
                "data_dir": str(custom_data),
                "fleet": {"A": 1, "B": 0, "C": 1, "E": 0, "S": 0},
            }), encoding="utf-8")

            with subprocess.Popen(
                [sys.executable, "-m", "pcmcp_swarm", "--config", str(custom_cfg),
                 "mcp", "--http", "--host", "127.0.0.1", "--port", "0"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=str(REPO_ROOT),
                env=_clean_env(home, {"PCMCP_HTTP_TOKEN": TOKEN}),
            ) as proc:
                try:
                    host, port, _ = _wait_http_startup(proc)
                    st, resp = _post_json(
                        host, port,
                        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                         "params": {"name": "swarm_status", "arguments": {}}},
                        headers={"Origin": f"http://127.0.0.1:{port}"},
                    )
                    self.assertEqual(st, 200)
                    self.assertFalse(resp["result"].get("isError"), msg=resp)
                    payload = json.loads(resp["result"]["content"][0]["text"])
                    self.assertEqual([b["bot"] for b in payload["bots"]], ["A", "C"])
                    self.assertTrue((custom_data / "logs" / "mcp.jsonl").exists())
                    self.assertFalse((home / ".pcmcp").exists())
                finally:
                    proc.terminate()
                    proc.wait(timeout=5)

    def test_explicit_config_path_overrides_env_without_mutating_os_environ(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_cfg = root / "env.json"
            explicit_cfg = root / "explicit.json"
            env_cfg.write_text(json.dumps({
                "data_dir": str(root / "env_data"),
                "fleet": {"A": 1, "B": 0, "C": 0, "E": 0, "S": 0},
            }), encoding="utf-8")
            explicit_cfg.write_text(json.dumps({
                "data_dir": str(root / "explicit_data"),
                "fleet": {"A": 0, "B": 2, "C": 0, "E": 0, "S": 0},
            }), encoding="utf-8")

            with mock.patch.dict(os.environ, {"PCMCP_CONFIG": str(env_cfg), "DO_NOT_TRACK": "1"}):
                before = dict(os.environ)
                resp = mcp_server.handle(
                    {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                     "params": {"name": "swarm_status", "arguments": {}}},
                    config_path=str(explicit_cfg),
                )
                self.assertEqual(dict(os.environ), before)
                self.assertFalse(resp["result"].get("isError"), msg=resp)
                payload = json.loads(resp["result"]["content"][0]["text"])
                self.assertEqual([b["bot"] for b in payload["bots"]], ["B", "B1"])

                # Default config_path=None continues to honor PCMCP_CONFIG.
                resp_env = mcp_server.handle(
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                     "params": {"name": "swarm_status", "arguments": {}}},
                )
                payload_env = json.loads(resp_env["result"]["content"][0]["text"])
                self.assertEqual([b["bot"] for b in payload_env["bots"]], ["A"])


class FreshInstallReadOnlyTests(unittest.TestCase):
    def test_fresh_install_read_tools_resources_and_scan_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            scan_dir = root / "folder"
            scan_dir.mkdir()

            reqs = [
                {"jsonrpc": "2.0", "id": 1, "method": "resources/list"},
                {"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": "pcmcp://registry"}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "swarm_status", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "swarm_meter", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                 "params": {"name": "swarm_scan", "arguments": {"root": str(scan_dir)}}},
            ]
            stdin_data = "\n".join(json.dumps(r) for r in reqs) + "\n"
            proc = subprocess.run(
                [sys.executable, "-m", "pcmcp_swarm", "mcp"],
                input=stdin_data,
                capture_output=True,
                text=True,
                cwd=str(REPO_ROOT),
                env=_clean_env(home),
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            replies = {r["id"]: r for r in (json.loads(line) for line in proc.stdout.splitlines() if line.strip()) if "id" in r}

            # resources/list omits pcmcp://registry when REGISTRY_KEY.md is absent.
            uris = [r["uri"] for r in replies[1]["result"]["resources"]]
            self.assertNotIn("pcmcp://registry", uris)

            # resources/read returns -32002 with an actionable pcmcp init hint.
            self.assertEqual(replies[2]["error"]["code"], -32002)
            self.assertIn("pcmcp init", replies[2]["error"]["message"])

            # swarm_status succeeds with valid JSON and isError unset.
            st_res = replies[3]["result"]
            self.assertFalse(st_res.get("isError"), msg=st_res)
            st_payload = json.loads(st_res["content"][0]["text"])
            self.assertEqual(st_payload["schema"], "pcmcp.status")
            self.assertGreater(len(st_payload["bots"]), 0)

            # swarm_meter succeeds with valid JSON and isError unset.
            mt_res = replies[4]["result"]
            self.assertFalse(mt_res.get("isError"), msg=mt_res)
            mt_payload = json.loads(mt_res["content"][0]["text"])
            self.assertEqual(mt_payload["schema"], "pcmcp.meter")
            self.assertEqual(mt_payload["fleet"], "GREEN")

            # swarm_scan returns the allowed_roots Gate refusal instead of FileNotFoundError.
            sc_res = replies[5]["result"]
            self.assertTrue(sc_res.get("isError"), msg=sc_res)
            sc_text = sc_res["content"][0]["text"]
            self.assertIn("allowed_roots", sc_text)
            self.assertNotIn("FileNotFoundError", sc_text)

            # No config, registry.json, or REGISTRY_KEY.md written to disk.
            pcmcp_dir = home / ".pcmcp"
            self.assertFalse((pcmcp_dir / "config.json").exists())
            self.assertFalse((pcmcp_dir / "data" / "registry.json").exists())
            self.assertFalse((pcmcp_dir / "data" / "REGISTRY_KEY.md").exists())

    def test_resources_list_includes_registry_once_key_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            data_dir.mkdir()
            (data_dir / "REGISTRY_KEY.md").write_text("# PCMCP Registry Key\n", encoding="utf-8")
            cfg = root / "config.json"
            cfg.write_text(json.dumps({"data_dir": str(data_dir)}), encoding="utf-8")

            resp = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "resources/list"}, config_path=str(cfg))
            uris = [r["uri"] for r in resp["result"]["resources"]]
            self.assertIn("pcmcp://registry", uris)

            read_resp = mcp_server.handle(
                {"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": "pcmcp://registry"}},
                config_path=str(cfg),
            )
            self.assertIn("PCMCP Registry Key", read_resp["result"]["contents"][0]["text"])


class StreamableHttpStartupTests(unittest.TestCase):
    def test_ipv4_ephemeral_port_same_origin_allowed_and_foreign_origin_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            with subprocess.Popen(
                [sys.executable, "-m", "pcmcp_swarm", "mcp", "--http", "--host", "127.0.0.1", "--port", "0"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=str(REPO_ROOT),
                env=_clean_env(home, {"PCMCP_HTTP_TOKEN": TOKEN}),
            ) as proc:
                try:
                    host, port, _ = _wait_http_startup(proc)
                    self.assertEqual(host, "127.0.0.1")
                    self.assertGreater(port, 0)

                    st, resp = _post_json(
                        host, port,
                        {"jsonrpc": "2.0", "id": 1, "method": "ping"},
                        headers={"Origin": f"http://127.0.0.1:{port}"},
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(resp["result"], {})

                    st_bad, _ = _post_json(
                        host, port,
                        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
                        headers={"Origin": "https://evil.example"},
                    )
                    self.assertEqual(st_bad, 403)
                finally:
                    proc.terminate()
                    proc.wait(timeout=5)

    @unittest.skipUnless(_ipv6_loopback_available(), "IPv6 loopback (::1) unavailable in this environment")
    def test_ipv6_loopback_bind_and_ephemeral_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            with subprocess.Popen(
                [sys.executable, "-m", "pcmcp_swarm", "mcp", "--http", "--host", "::1", "--port", "0"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=str(REPO_ROOT),
                env=_clean_env(home, {"PCMCP_HTTP_TOKEN": TOKEN}),
            ) as proc:
                try:
                    host, port, stderr_head = _wait_http_startup(proc)
                    self.assertEqual(host, "[::1]")
                    self.assertGreater(port, 0)
                    self.assertIn(f"http://[::1]:{port}/mcp", stderr_head)
                    self.assertNotIn("WARNING: not bound to loopback", stderr_head)

                    st, resp = _post_json(
                        host, port,
                        {"jsonrpc": "2.0", "id": 1, "method": "ping"},
                        headers={"Origin": f"http://[::1]:{port}"},
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(resp["result"], {})

                    st_bad, _ = _post_json(
                        host, port,
                        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
                        headers={"Origin": "https://evil.example"},
                    )
                    self.assertEqual(st_bad, 403)
                finally:
                    proc.terminate()
                    proc.wait(timeout=5)

    def test_occupied_port_exits_cleanly_without_traceback(self):
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        occupied_port = blocker.getsockname()[1]
        try:
            with tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp) / "home"
                home.mkdir()
                proc = subprocess.run(
                    [sys.executable, "-m", "pcmcp_swarm", "mcp", "--http",
                     "--host", "127.0.0.1", "--port", str(occupied_port)],
                    capture_output=True,
                    text=True,
                    cwd=str(REPO_ROOT),
                    env=_clean_env(home, {"PCMCP_HTTP_TOKEN": TOKEN}),
                    timeout=15,
                )
                self.assertNotEqual(proc.returncode, 0)
                self.assertNotIn("Traceback", proc.stderr)
                error_lines = [ln for ln in proc.stderr.splitlines() if ln.startswith("error: ")]
                self.assertEqual(len(error_lines), 1, msg=proc.stderr)
        finally:
            blocker.close()

    def test_non_loopback_ipv6_host_added_bracketed_to_allowed_hosts(self):
        captured = {}

        class FakeServerV6:
            def __init__(self, addr, handler_cls):
                captured["addr"] = addr
                self.server_address = (addr[0], 9999, 0, 0)

            def serve_forever(self):
                raise KeyboardInterrupt()

            def server_close(self):
                captured["closed"] = True

        def fake_make_handler(token, allowed_hosts, allowed_origins, config_path=None):
            captured["allowed_hosts"] = allowed_hosts
            captured["allowed_origins"] = allowed_origins
            captured["config_path"] = config_path
            return object()

        import io
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"PCMCP_HTTP_TOKEN": TOKEN}):
            with mock.patch.object(mcp_http, "_ThreadingHTTPServerV6", FakeServerV6), \
                 mock.patch.object(mcp_http, "make_handler", fake_make_handler), \
                 mock.patch.object(sys, "stderr", err):
                rc = mcp_http.serve_http(host="[2001:db8::1]", port=0, config_path="/tmp/fake.json")

        self.assertEqual(rc, 0)
        self.assertIn("http://[2001:db8::1]:9999/mcp", err.getvalue())
        self.assertIn("WARNING: not bound to loopback", err.getvalue())
        self.assertEqual(captured["addr"], ("2001:db8::1", 0))
        self.assertIn("[2001:db8::1]", captured["allowed_hosts"])
        self.assertIn("http://[::1]:9999", captured["allowed_origins"])
        self.assertIn("http://127.0.0.1:9999", captured["allowed_origins"])
        self.assertIn("http://localhost:9999", captured["allowed_origins"])
        self.assertEqual(captured["config_path"], "/tmp/fake.json")
        self.assertTrue(captured.get("closed"))


if __name__ == "__main__":
    unittest.main()
