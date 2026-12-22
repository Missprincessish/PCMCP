"""Unit and stdio end-to-end tests for confined MCP Roots support (stdlib only)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pcmcp_swarm import config as config_mod
from pcmcp_swarm import mcp_server
from pcmcp_swarm import registry as reg_mod
from pcmcp_swarm.util import atomic_write_json, read_jsonl


def _file_uri(path: Path) -> str:
    return path.resolve().as_uri()


def _init_workspace(tmp: Path, allow_approval: bool = True, allow_real: bool = True):
    owner_root = tmp / "projects"
    alpha = owner_root / "alpha"
    beta = owner_root / "beta"
    outside = tmp / "outside"
    for d in (alpha, beta, outside):
        d.mkdir(parents=True, exist_ok=True)
    (alpha / "notes.txt").write_text("alpha notes\n", encoding="utf-8")
    (beta / "report.pdf").write_bytes(b"%PDF beta")
    (outside / "secret.txt").write_text("do not touch\n", encoding="utf-8")

    cfg_path = tmp / "pcmcp" / "config.json"
    data_dir = tmp / "pcmcp" / "data"
    cfg = config_mod.defaults(cfg_path.parent)
    cfg["data_dir"] = str(data_dir)
    cfg["allowed_roots"] = [str(owner_root.resolve())]
    cfg["mcp"] = {
        "allow_approval": allow_approval,
        "allow_real_execution": allow_real,
        "allow_screenshots": False,
    }
    atomic_write_json(cfg_path, cfg)
    paths = config_mod.data_paths(cfg)
    reg = reg_mod.build(cfg["fleet"])
    reg_mod.save(paths["registry"], reg)
    return cfg_path, cfg, paths, owner_root, alpha, beta, outside


class ParseAndConfineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pcmcp_roots_parse_"))
        self.owner = self.tmp / "projects"
        self.alpha = self.owner / "alpha"
        self.spaced = self.owner / "my project"
        self.outside = self.tmp / "outside"
        for d in (self.alpha, self.spaced, self.outside):
            d.mkdir(parents=True, exist_ok=True)
        self.regular_file = self.alpha / "a.txt"
        self.regular_file.write_text("x", encoding="utf-8")
        self.symlink_escape = self.owner / "escape_link"
        try:
            os.symlink(self.outside, self.symlink_escape)
            self.has_symlink = True
        except OSError:
            self.has_symlink = False

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_valid_file_uris_and_percent_encoding(self):
        self.assertEqual(mcp_server._parse_file_root_uri(_file_uri(self.alpha)), os.path.realpath(self.alpha))
        self.assertEqual(mcp_server._parse_file_root_uri(_file_uri(self.spaced)), os.path.realpath(self.spaced))
        localhost_uri = _file_uri(self.alpha).replace("file:///", "file://localhost/", 1)
        self.assertEqual(mcp_server._parse_file_root_uri(localhost_uri), os.path.realpath(self.alpha))

    def test_invalid_uris_rejected(self):
        bad = [
            "",
            None,
            123,
            "https://example.com/alpha",
            "file://evil.example/tmp",
            "file:relative/path",
            _file_uri(self.alpha) + "?token=secret",
            _file_uri(self.alpha) + "#frag",
            _file_uri(self.regular_file),
            _file_uri(self.owner / "does_not_exist"),
        ]
        for uri in bad:
            self.assertIsNone(mcp_server._parse_file_root_uri(uri), msg=repr(uri))

    def test_confine_rejects_outside_traversal_and_symlink_escape(self):
        raw = [
            {"uri": _file_uri(self.alpha)},
            {"uri": _file_uri(self.alpha)},  # duplicate deduplicated
            {"uri": _file_uri(self.outside)},
            {"uri": _file_uri(self.alpha) + "/../../outside"},
            {"uri": "file:../outside"},
            "not-a-dict",
        ]
        expected_rejected = 4
        if self.has_symlink:
            raw.append({"uri": _file_uri(self.symlink_escape)})
            expected_rejected += 1
        accepted, rejected = mcp_server._confine_roots(raw, [str(self.owner.resolve())])
        self.assertEqual(accepted, [os.path.realpath(self.alpha)])
        self.assertEqual(rejected, expected_rejected)


class SessionAndToolsRootsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pcmcp_roots_sess_"))
        (self.cfg_path, self.cfg, self.paths, self.owner_root,
         self.alpha, self.beta, self.outside) = _init_workspace(self.tmp)
        self._old_env = os.environ.get("PCMCP_CONFIG")
        os.environ["PCMCP_CONFIG"] = str(self.cfg_path)

    def tearDown(self):
        if self._old_env is None:
            os.environ.pop("PCMCP_CONFIG", None)
        else:
            os.environ["PCMCP_CONFIG"] = self._old_env
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _init_session(self, capabilities: dict) -> mcp_server.McpSession:
        sess = mcp_server.McpSession()
        resp = mcp_server.handle({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": capabilities},
        }, session=sess)
        self.assertEqual(resp["result"]["protocolVersion"], "2025-06-18")
        return sess

    def _call_tool(self, sess, rid: int, name: str, arguments: dict):
        return mcp_server.handle({
            "jsonrpc": "2.0", "id": rid, "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }, session=sess)

    def test_capabilities_and_notification_dispatch(self):
        sess = self._init_session({"roots": {"listChanged": True}})
        self.assertTrue(sess.client_supports_roots)
        self.assertTrue(sess.client_roots_list_changed)
        self.assertIsNone(mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, session=sess))
        out = sess.drain_outgoing()
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["method"], "roots/list")
        self.assertIn("id", out[0])

        self.assertIsNone(mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/roots/list_changed"}, session=sess))
        out2 = sess.drain_outgoing()
        self.assertEqual(len(out2), 1)
        self.assertEqual(out2[0]["method"], "roots/list")
        self.assertNotEqual(out[0]["id"], out2[0]["id"])

    def test_non_roots_client_skips_roots_list_and_uses_static_allowed_roots(self):
        sess = self._init_session({})
        self.assertFalse(sess.client_supports_roots)
        self.assertIsNone(mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, session=sess))
        self.assertEqual(sess.drain_outgoing(), [])

        r_alpha = self._call_tool(sess, 2, "swarm_scan", {"root": str(self.alpha)})
        self.assertFalse(r_alpha["result"].get("isError", False))
        r_beta = self._call_tool(sess, 3, "swarm_scan", {"root": str(self.beta)})
        self.assertFalse(r_beta["result"].get("isError", False))

    def test_confined_roots_enforced_across_scan_approve_execute_undo_and_refresh(self):
        sess = self._init_session({"roots": {"listChanged": True}})
        mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, session=sess)
        req1 = sess.drain_outgoing()[0]

        # Reply with alpha (allowed) and outside (unapproved)
        self.assertIsNone(mcp_server.handle({
            "jsonrpc": "2.0", "id": req1["id"],
            "result": {"roots": [{"uri": _file_uri(self.alpha)}, {"uri": _file_uri(self.outside)}]},
        }, session=sess))

        # Scan inside alpha succeeds; scan inside beta (sibling inside owner_root) is refused
        r_alpha = self._call_tool(sess, 10, "swarm_scan", {"root": str(self.alpha)})
        self.assertFalse(r_alpha["result"].get("isError", False), r_alpha)
        plan_hash = r_alpha["result"]["content"][0]["text"].splitlines()[0].split()[1]

        r_beta_refused = self._call_tool(sess, 11, "swarm_scan", {"root": str(self.beta)})
        self.assertTrue(r_beta_refused["result"].get("isError"))
        self.assertIn("REFUSED:", r_beta_refused["result"]["content"][0]["text"])

        # Approve, execute (dry + real), and undo on alpha's plan succeed while confined to alpha
        r_app = self._call_tool(sess, 12, "swarm_approve", {"ref": plan_hash})
        self.assertFalse(r_app["result"].get("isError", False), r_app)
        r_dry = self._call_tool(sess, 13, "swarm_execute", {"ref": plan_hash, "for_real": False})
        self.assertFalse(r_dry["result"].get("isError", False), r_dry)
        r_exec = self._call_tool(sess, 14, "swarm_execute", {"ref": plan_hash, "for_real": True})
        self.assertFalse(r_exec["result"].get("isError", False), r_exec)

        # Now client switches workspace to beta via notifications/roots/list_changed
        mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/roots/list_changed"}, session=sess)
        req2 = sess.drain_outgoing()[0]
        mcp_server.handle({
            "jsonrpc": "2.0", "id": req2["id"],
            "result": {"roots": [{"uri": _file_uri(self.beta)}]},
        }, session=sess)

        # Alpha's plan is now refused across scan, approve, execute, and undo!
        for idx, (tool, args) in enumerate([
            ("swarm_scan", {"root": str(self.alpha)}),
            ("swarm_approve", {"ref": plan_hash}),
            ("swarm_execute", {"ref": plan_hash, "for_real": False}),
            ("swarm_undo", {"ref": plan_hash}),
        ], start=20):
            res = self._call_tool(sess, idx, tool, args)
            self.assertTrue(res["result"].get("isError"), f"{tool} should be refused after workspace switch: {res}")
            self.assertIn("REFUSED:", res["result"]["content"][0]["text"])

        # Beta now succeeds
        r_beta_ok = self._call_tool(sess, 30, "swarm_scan", {"root": str(self.beta)})
        self.assertFalse(r_beta_ok["result"].get("isError", False), r_beta_ok)

        # Switch back to alpha so undo can restore cleanly
        mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/roots/list_changed"}, session=sess)
        req3 = sess.drain_outgoing()[0]
        mcp_server.handle({
            "jsonrpc": "2.0", "id": req3["id"],
            "result": {"roots": [{"uri": _file_uri(self.alpha)}]},
        }, session=sess)
        r_undo = self._call_tool(sess, 31, "swarm_undo", {"ref": plan_hash})
        self.assertFalse(r_undo["result"].get("isError", False), r_undo)

        # Verify config.json on disk was never modified with client roots
        disk_cfg = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(disk_cfg["allowed_roots"], [str(self.owner_root.resolve())])

        # Verify mcp.jsonl logged roots/refresh events
        events = [e for e in read_jsonl(self.paths["root"] / "logs" / "mcp.jsonl") if e.get("event") == "roots/refresh"]
        self.assertEqual(len(events), 3)
        self.assertEqual(events[0]["source"], "notifications/initialized")
        self.assertEqual(events[0]["accepted"], 1)
        self.assertEqual(events[0]["rejected"], 1)
        self.assertEqual(events[0]["level"], "warning")
        self.assertEqual(events[1]["source"], "notifications/roots/list_changed")
        self.assertEqual(events[1]["accepted"], 1)
        self.assertEqual(events[1]["rejected"], 0)

    def test_empty_or_out_of_bounds_client_roots_refuse_with_gate(self):
        # First create a plan with static roots so we can test approve/execute/undo too
        r_init_plan = self._call_tool(None, 1, "swarm_scan", {"root": str(self.alpha)})
        plan_hash = r_init_plan["result"]["content"][0]["text"].splitlines()[0].split()[1]

        for label, roots_payload in [
            ("empty", []),
            ("out_of_bounds_only", [{"uri": _file_uri(self.outside)}]),
        ]:
            sess = self._init_session({"roots": {"listChanged": True}})
            mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, session=sess)
            req = sess.drain_outgoing()[0]
            mcp_server.handle({"jsonrpc": "2.0", "id": req["id"], "result": {"roots": roots_payload}}, session=sess)
            self.assertEqual(sess.confined_roots, [])
            for idx, (tool, args) in enumerate([
                ("swarm_scan", {"root": str(self.alpha)}),
                ("swarm_approve", {"ref": plan_hash}),
                ("swarm_execute", {"ref": plan_hash, "for_real": False}),
                ("swarm_undo", {"ref": plan_hash}),
            ], start=10):
                res = self._call_tool(sess, idx, tool, args)
                self.assertTrue(res["result"].get("isError"), f"{label}/{tool} must refuse")
                text = res["result"]["content"][0]["text"]
                self.assertIn("REFUSED:", text)
                self.assertIn("allowed_roots", text)

    def test_stale_malformed_error_responses_and_bounded_pending(self):
        sess = self._init_session({"roots": {"listChanged": True}})
        # Flood notifications without answering to verify pending correlation map stays bounded
        for _ in range(mcp_server.MAX_PENDING_REQUESTS + 10):
            mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/roots/list_changed"}, session=sess)
        outgoing = sess.drain_outgoing()
        self.assertLessEqual(len(sess._pending), mcp_server.MAX_PENDING_REQUESTS)

        # Answer latest first, then send an older (stale) response -> older must not overwrite newer
        latest_id = outgoing[-1]["id"]
        earlier_id = outgoing[-2]["id"]
        mcp_server.handle({"jsonrpc": "2.0", "id": latest_id, "result": {"roots": [{"uri": _file_uri(self.beta)}]}}, session=sess)
        self.assertEqual(sess.confined_roots, [os.path.realpath(self.beta)])
        mcp_server.handle({"jsonrpc": "2.0", "id": earlier_id, "result": {"roots": [{"uri": _file_uri(self.alpha)}]}}, session=sess)
        self.assertEqual(sess.confined_roots, [os.path.realpath(self.beta)])

        # Unknown id, error response, and malformed result do not crash or clobber state
        mcp_server.handle({"jsonrpc": "2.0", "id": "unknown-99", "result": {"roots": []}}, session=sess)
        mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/roots/list_changed"}, session=sess)
        err_req = sess.drain_outgoing()[0]
        mcp_server.handle({"jsonrpc": "2.0", "id": err_req["id"], "error": {"code": -32601, "message": "unsupported"}}, session=sess)
        mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/roots/list_changed"}, session=sess)
        bad_req = sess.drain_outgoing()[0]
        mcp_server.handle({"jsonrpc": "2.0", "id": bad_req["id"], "result": {"roots": "not-a-list"}}, session=sess)
        self.assertEqual(sess.confined_roots, [os.path.realpath(self.beta)])


class StdioSubprocessE2ETests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pcmcp_roots_e2e_"))
        (self.cfg_path, self.cfg, self.paths, self.owner_root,
         self.alpha, self.beta, self.outside) = _init_workspace(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_stdio_subprocess_roots_negotiation_and_refresh(self):
        repo_root = str(Path(__file__).resolve().parent.parent)
        env = dict(os.environ, PCMCP_CONFIG=str(self.cfg_path),
                   PYTHONPATH=repo_root + os.pathsep + os.environ.get("PYTHONPATH", ""))
        proc = subprocess.Popen(
            [sys.executable, "-m", "pcmcp_swarm", "mcp"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=env, cwd=repo_root,
        )
        try:
            def send(obj):
                proc.stdin.write(json.dumps(obj) + "\n")
                proc.stdin.flush()

            def recv(skip_logging=True):
                while True:
                    line = proc.stdout.readline()
                    if not line:
                        self.fail(f"unexpected EOF from server; stderr={proc.stderr.read()}")
                    msg = json.loads(line)
                    if skip_logging and msg.get("method") == "notifications/message":
                        continue
                    return msg

            send({
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {"roots": {"listChanged": True}},
                           "clientInfo": {"name": "test-ide", "version": "1.0"}},
            })
            init_resp = recv()
            self.assertEqual(init_resp["id"], 1)
            self.assertEqual(init_resp["result"]["protocolVersion"], "2025-06-18")

            send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            roots_req = recv()
            self.assertEqual(roots_req["method"], "roots/list")
            self.assertIn("id", roots_req)

            send({
                "jsonrpc": "2.0", "id": roots_req["id"],
                "result": {"roots": [{"uri": _file_uri(self.alpha)}, {"uri": _file_uri(self.outside)}]},
            })

            # Scan alpha -> OK
            send({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                  "params": {"name": "swarm_scan", "arguments": {"root": str(self.alpha)}}})
            r2 = recv()
            self.assertEqual(r2["id"], 2)
            self.assertFalse(r2["result"].get("isError", False), r2)

            # Scan beta -> REFUSED
            send({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                  "params": {"name": "swarm_scan", "arguments": {"root": str(self.beta)}}})
            r3 = recv()
            self.assertEqual(r3["id"], 3)
            self.assertTrue(r3["result"].get("isError"))

            # Switch to beta via notifications/roots/list_changed
            send({"jsonrpc": "2.0", "method": "notifications/roots/list_changed"})
            roots_req2 = recv()
            self.assertEqual(roots_req2["method"], "roots/list")
            self.assertNotEqual(roots_req2["id"], roots_req["id"])
            send({"jsonrpc": "2.0", "id": roots_req2["id"], "result": {"roots": [{"uri": _file_uri(self.beta)}]}})

            # Scan beta -> OK, scan alpha -> REFUSED
            send({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                  "params": {"name": "swarm_scan", "arguments": {"root": str(self.beta)}}})
            r4 = recv()
            self.assertFalse(r4["result"].get("isError", False), r4)

            send({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                  "params": {"name": "swarm_scan", "arguments": {"root": str(self.alpha)}}})
            r5 = recv()
            self.assertTrue(r5["result"].get("isError"))

            proc.stdin.close()
            self.assertEqual(proc.wait(timeout=10), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None and not stream.closed:
                    stream.close()


if __name__ == "__main__":
    unittest.main()
