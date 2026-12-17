"""Regression tests for malformed JSON-RPC inputs on MCP stdio and Streamable HTTP."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from pcmcp_swarm import mcp_http, mcp_server

REPO_ROOT = Path(__file__).resolve().parents[1]


class HandleValidationTests(unittest.TestCase):
    def test_non_dict_request_returns_invalid_request(self):
        for payload in ([], [{"jsonrpc": "2.0", "id": 1, "method": "ping"}], 123, "ping", True, None):
            resp = mcp_server.handle(payload)
            self.assertEqual(resp["error"]["code"], -32600, msg=repr(payload))
            self.assertIsNone(resp["id"])

    def test_notification_without_id_returns_none(self):
        self.assertIsNone(mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_non_string_or_missing_method_returns_invalid_request(self):
        for req in (
            {"jsonrpc": "2.0", "id": 1},
            {"jsonrpc": "2.0", "id": 2, "method": None},
            {"jsonrpc": "2.0", "id": 3, "method": 42},
            {"jsonrpc": "2.0", "id": 4, "method": ["ping"]},
        ):
            resp = mcp_server.handle(req)
            self.assertEqual(resp["id"], req["id"])
            self.assertEqual(resp["error"]["code"], -32600, msg=repr(req))

    def test_initialize_params_omitted_vs_invalid(self):
        ok = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertIn("result", ok)
        self.assertEqual(ok["result"]["protocolVersion"], mcp_server.SUPPORTED_VERSIONS[-1])

        for bad_params in (None, [], "2025-06-18", 123):
            resp = mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": bad_params})
            self.assertEqual(resp["id"], 2)
            self.assertEqual(resp["error"]["code"], -32602, msg=repr(bad_params))

    def test_resources_read_invalid_params(self):
        for bad_params in (None, [], "pcmcp://registry", 123):
            resp = mcp_server.handle({"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": bad_params})
            self.assertEqual(resp["id"], 3)
            self.assertEqual(resp["error"]["code"], -32602, msg=repr(bad_params))

    def test_tools_call_invalid_params_name_and_arguments(self):
        for bad_params in (None, [], "swarm_status", 123):
            resp = mcp_server.handle({"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": bad_params})
            self.assertEqual(resp["error"]["code"], -32602, msg=repr(bad_params))

        for bad_name in (None, ["swarm_status"], {"name": "swarm_status"}, 99, True):
            resp = mcp_server.handle(
                {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": bad_name, "arguments": {}}}
            )
            self.assertEqual(resp["id"], 11)
            self.assertEqual(resp["error"]["code"], -32602, msg=repr(bad_name))

        for bad_args in ([], ["a"], "not-a-dict", 42, True, False):
            resp = mcp_server.handle(
                {"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {"name": "swarm_status", "arguments": bad_args}}
            )
            self.assertEqual(resp["id"], 12)
            self.assertEqual(resp["error"]["code"], -32602, msg=repr(bad_args))

    def test_tools_call_omitted_or_null_arguments_defaults_to_empty_dict(self):
        seen = []

        def fake_status(args):
            seen.append(args)
            return "ok"

        tmp = Path(tempfile.mkdtemp(prefix="pcmcp_malformed_"))
        paths = {"root": tmp}
        with mock.patch.dict(mcp_server.HANDLERS, {"swarm_status": (fake_status, {})}), \
             mock.patch.object(mcp_server, "_ctx", return_value=({}, paths)), \
             mock.patch.object(mcp_server, "_log_call"):
            r1 = mcp_server.handle({"jsonrpc": "2.0", "id": 20, "method": "tools/call", "params": {"name": "swarm_status"}})
            r2 = mcp_server.handle(
                {"jsonrpc": "2.0", "id": 21, "method": "tools/call", "params": {"name": "swarm_status", "arguments": None}}
            )
        self.assertIn("result", r1)
        self.assertIn("result", r2)
        self.assertEqual(seen, [{}, {}])


class StdioServeRecoveryTests(unittest.TestCase):
    def test_subprocess_recovers_after_bad_first_line_and_malformed_requests(self):
        tmp = tempfile.mkdtemp(prefix="pcmcp_stdio_malformed_")
        env = dict(os.environ, HOME=tmp, PCMCP_CONFIG=os.path.join(tmp, "config.json"))
        lines = [
            "{not valid json",
            json.dumps([{"jsonrpc": "2.0", "id": 1, "method": "ping"}]),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": None}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": ["bad"], "arguments": {}}}),
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "swarm_scan", "arguments": []}}),
            json.dumps({"jsonrpc": "2.0", "id": 5, "method": "ping"}),
        ]
        proc = subprocess.run(
            [sys.executable, "-m", "pcmcp_swarm", "mcp"],
            input="\n".join(lines) + "\n",
            text=True,
            capture_output=True,
            cwd=str(REPO_ROOT),
            env=env,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr!r}")
        responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(responses), 6, msg=repr(responses))
        self.assertEqual(responses[0]["error"]["code"], -32700)
        self.assertIsNone(responses[0]["id"])
        self.assertEqual(responses[1]["error"]["code"], -32600)
        self.assertEqual(responses[2]["id"], 2)
        self.assertEqual(responses[2]["error"]["code"], -32602)
        self.assertEqual(responses[3]["id"], 3)
        self.assertEqual(responses[3]["error"]["code"], -32602)
        self.assertEqual(responses[4]["id"], 4)
        self.assertEqual(responses[4]["error"]["code"], -32602)
        self.assertEqual(responses[5], {"jsonrpc": "2.0", "id": 5, "result": {}})

    def test_serve_guards_unexpected_handle_exception(self):
        stdin = io.StringIO(
            json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}) + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 8, "method": "ping"}) + "\n"
        )
        stdout = io.StringIO()
        stderr = io.StringIO()
        calls = {"n": 0}

        def flaky_handle(req):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("boom secret")
            return {"jsonrpc": "2.0", "id": req["id"], "result": {}}

        with mock.patch.object(sys, "stdin", stdin), \
             mock.patch.object(sys, "stdout", stdout), \
             mock.patch.object(sys, "stderr", stderr), \
             mock.patch.object(mcp_server, "handle", side_effect=flaky_handle):
            rc = mcp_server.serve()

        self.assertEqual(rc, 0)
        responses = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(responses), 2)
        self.assertEqual(responses[0]["id"], 7)
        self.assertEqual(responses[0]["error"]["code"], -32603)
        self.assertNotIn("secret", json.dumps(responses[0]))
        self.assertEqual(responses[1], {"jsonrpc": "2.0", "id": 8, "result": {}})


class HttpMalformedInputTests(unittest.TestCase):
    def setUp(self):
        self.token = "t" * 32
        self.srv = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            mcp_http.make_handler(self.token, set(mcp_http.LOOPBACK_NAMES), set()),
        )
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def _post(self, payload):
        url = f"http://127.0.0.1:{self.port}/mcp"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.token}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                txt = r.read().decode("utf-8")
                return r.status, (json.loads(txt) if txt else None)
        except urllib.error.HTTPError as e:
            txt = e.read().decode("utf-8")
            return e.code, (json.loads(txt) if txt else None)

    def test_wrong_typed_fields_return_jsonrpc_32602_not_http_500(self):
        cases = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": None},
            {"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": None},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": None},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": ["bad"], "arguments": {}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "swarm_scan", "arguments": 123}},
        ]
        for payload in cases:
            status, body = self._post(payload)
            self.assertEqual(status, 200, msg=f"payload={payload!r} status={status} body={body!r}")
            self.assertEqual(body["id"], payload["id"])
            self.assertEqual(body["error"]["code"], -32602, msg=repr(body))


if __name__ == "__main__":
    unittest.main()
