"""Unit tests for safe read-only MCP bootstrap, single-prefix actionable refusals,
config defaults/init scaffolding, and the local owner-only `pcmcp config` CLI helper.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from pcmcp_swarm import config as config_mod
from pcmcp_swarm import mcp_http, mcp_server
from pcmcp_swarm import registry as reg_mod

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_cli(env: dict, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "pcmcp_swarm", *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(REPO_ROOT),
    )


class McpBootstrapAndConfigCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pcmcp_mcp_bootstrap_"))
        self.cfg_path = self.tmp / "fresh_workspace" / "config.json"
        self._old_env = {
            "PCMCP_CONFIG": os.environ.get("PCMCP_CONFIG"),
            "PCMCP_NO_REAL_REPORTS": os.environ.get("PCMCP_NO_REAL_REPORTS"),
        }
        os.environ["PCMCP_CONFIG"] = str(self.cfg_path)
        os.environ["PCMCP_NO_REAL_REPORTS"] = "1"
        self.env = dict(os.environ)

    def tearDown(self):
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _call_tool(self, name: str, arguments: dict | None = None) -> dict:
        resp = mcp_server.handle({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        })
        self.assertIsNotNone(resp)
        self.assertIn("result", resp, resp)
        return resp["result"]

    def test_config_defaults_include_explicit_false_mcp_gates_and_empty_roots(self):
        d = config_mod.defaults(self.tmp)
        self.assertEqual(d["allowed_roots"], [])
        self.assertEqual(
            d["mcp"],
            {
                "allow_approval": False,
                "allow_real_execution": False,
                "allow_screenshots": False,
                "allow_analytics_read": False,
            },
        )

    def test_registry_missing_message_suggests_pcmcp_init(self):
        missing = self.tmp / "does_not_exist" / "registry.json"
        with self.assertRaises(FileNotFoundError) as cm:
            reg_mod.load(missing)
        msg = str(cm.exception)
        self.assertIn("pcmcp init", msg)
        self.assertNotIn("python3 -m pcmcp_swarm init", msg)

    def test_uninitialized_readonly_mcp_calls_succeed_without_mutating_state(self):
        self.assertFalse(self.cfg_path.exists())
        cfg = config_mod.load()
        paths = config_mod.data_paths(cfg)
        self.assertFalse(paths["registry"].exists())

        # swarm_status
        res = self._call_tool("swarm_status")
        self.assertFalse(res.get("isError"), res)
        st = json.loads(res["content"][0]["text"])
        self.assertEqual(st["schema"], "pcmcp.status")
        self.assertFalse(st["initialized"])
        self.assertEqual(st["config_path"], str(self.cfg_path))
        self.assertEqual(st["allowed_roots"], [])
        self.assertEqual(
            st["mcp_gates"],
            {
                "allow_approval": False,
                "allow_real_execution": False,
                "allow_screenshots": False,
                "allow_analytics_read": False,
            },
        )
        self.assertIn("allowed_roots", st.get("setup_note", ""))
        self.assertGreater(len(st["bots"]), 0)

        # swarm_meter
        res = self._call_tool("swarm_meter")
        self.assertFalse(res.get("isError"), res)
        meter = json.loads(res["content"][0]["text"])
        self.assertEqual(meter["schema"], "pcmcp.meter")
        self.assertEqual(meter["fleet"], "GREEN")
        self.assertGreater(len(meter["bots"]), 0)

        # swarm_plan_list
        res = self._call_tool("swarm_plan_list")
        self.assertFalse(res.get("isError"), res)
        self.assertEqual(json.loads(res["content"][0]["text"]), [])

        # resources/read pcmcp://registry
        rresp = mcp_server.handle({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "resources/read",
            "params": {"uri": "pcmcp://registry"},
        })
        self.assertIn("result", rresp, rresp)
        rtext = rresp["result"]["contents"][0]["text"]
        self.assertIn("# PCMCP Registry Key", rtext)
        self.assertIn("initialized: false", rtext)
        self.assertIn(f"config_path: {self.cfg_path}", rtext)
        self.assertIn("allowed_roots: []", rtext)
        self.assertIn('"allow_approval": false', rtext)

        # Read-only calls must never create config.json or registry.json
        self.assertFalse(self.cfg_path.exists())
        self.assertFalse(paths["registry"].exists())

    def test_scan_refusal_when_allowed_roots_empty_has_single_prefix_path_and_command(self):
        project = self.tmp / "my_project"
        project.mkdir()
        res = self._call_tool("swarm_scan", {"root": str(project)})
        self.assertTrue(res.get("isError"))
        txt = res["content"][0]["text"]
        self.assertTrue(txt.startswith("REFUSED: "), txt)
        self.assertNotIn("REFUSED: refused:", txt.lower())
        self.assertIn(str(self.cfg_path), txt)
        self.assertIn(f"pcmcp config root add {project}", txt)

    def test_all_gate_refusals_have_single_prefix_config_path_and_set_gate_command(self):
        cases = [
            ("swarm_approve", {"ref": "latest"}, "allow_approval"),
            ("swarm_execute", {"ref": "latest", "for_real": True}, "allow_real_execution"),
            ("swarm_screenshot", {"target": "full"}, "allow_screenshots"),
            ("analytics_summary", {}, "allow_analytics_read"),
            ("analytics_changes", {}, "allow_analytics_read"),
        ]
        for tool_name, arguments, gate_name in cases:
            with self.subTest(tool=tool_name, gate=gate_name):
                res = self._call_tool(tool_name, arguments)
                self.assertTrue(res.get("isError"), res)
                txt = res["content"][0]["text"]
                self.assertTrue(txt.startswith("REFUSED: "), txt)
                self.assertNotIn("refused: refused:", txt.lower())
                self.assertIn(str(self.cfg_path), txt)
                self.assertIn(f"pcmcp config gate enable {gate_name}", txt)

    def test_http_transport_shares_bootstrap_and_refusal_behavior(self):
        token = "x" * 32
        srv = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            mcp_http.make_handler(token, set(mcp_http.LOOPBACK_NAMES), set()),
        )
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            url = f"http://127.0.0.1:{port}/mcp"

            def post(payload: dict) -> dict:
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=10) as resp:
                    self.assertEqual(resp.status, 200)
                    return json.loads(resp.read().decode("utf-8"))

            status_resp = post({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "swarm_status", "arguments": {}},
            })
            self.assertFalse(status_resp["result"].get("isError"))
            st = json.loads(status_resp["result"]["content"][0]["text"])
            self.assertFalse(st["initialized"])
            self.assertEqual(st["config_path"], str(self.cfg_path))

            gate_resp = post({
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "swarm_approve", "arguments": {"ref": "latest"}},
            })
            self.assertTrue(gate_resp["result"].get("isError"))
            txt = gate_resp["result"]["content"][0]["text"]
            self.assertTrue(txt.startswith("REFUSED: "), txt)
            self.assertNotIn("refused: refused:", txt.lower())
            self.assertIn(str(self.cfg_path), txt)
            self.assertIn("pcmcp config gate enable allow_approval", txt)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_init_scaffolds_explicit_mcp_block_and_marks_initialized(self):
        r = _run_cli(self.env, "init")
        self.assertEqual(r.returncode, 0, r.stderr)
        raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(
            raw["mcp"],
            {
                "allow_approval": False,
                "allow_real_execution": False,
                "allow_screenshots": False,
                "allow_analytics_read": False,
            },
        )
        self.assertEqual(raw["allowed_roots"], [])

        # Re-running init preserves existing owner gate choices
        r = _run_cli(self.env, "config", "gate", "enable", "allow_approval")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = _run_cli(self.env, "init")
        self.assertEqual(r.returncode, 0, r.stderr)
        raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        self.assertTrue(raw["mcp"]["allow_approval"])
        self.assertFalse(raw["mcp"]["allow_real_execution"])

        # swarm_status now reports initialized=True
        res = self._call_tool("swarm_status")
        st = json.loads(res["content"][0]["text"])
        self.assertTrue(st["initialized"])

    def test_cli_config_show_add_remove_root_and_set_gate(self):
        # Pre-seed an unrelated field to ensure atomic updates only touch target keys
        self.cfg_path.parent.mkdir(parents=True, exist_ok=True)
        self.cfg_path.write_text(json.dumps({"fleet": {"A": 2, "B": 4, "C": 1, "E": 1, "S": 1}}), encoding="utf-8")

        root_a = self.tmp / "folder_a"
        root_b = self.tmp / "folder_b"
        root_a.mkdir()
        root_b.mkdir()

        # root add
        r = _run_cli(self.env, "config", "root", "add", str(root_a))
        self.assertEqual(r.returncode, 0, r.stderr)
        r = _run_cli(self.env, "config", "root", "add", str(root_b))
        self.assertEqual(r.returncode, 0, r.stderr)
        raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(raw["allowed_roots"], sorted([str(root_a.resolve()), str(root_b.resolve())]))
        self.assertEqual(raw["fleet"]["A"], 2)  # untouched

        # root remove
        r = _run_cli(self.env, "config", "root", "remove", str(root_a))
        self.assertEqual(r.returncode, 0, r.stderr)
        raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(raw["allowed_roots"], [str(root_b.resolve())])

        # gate enable/disable
        r = _run_cli(self.env, "config", "gate", "enable", "allow_analytics_read")
        self.assertEqual(r.returncode, 0, r.stderr)
        raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        self.assertTrue(raw["mcp"]["allow_analytics_read"])
        self.assertEqual(raw["fleet"]["A"], 2)  # untouched

        r = _run_cli(self.env, "config", "gate", "disable", "allow_analytics_read")
        self.assertEqual(r.returncode, 0, r.stderr)
        raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        self.assertFalse(raw["mcp"]["allow_analytics_read"])

        # unknown gate rejected
        r = _run_cli(self.env, "config", "gate", "enable", "allow_everything")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("unknown MCP gate", r.stderr)
        raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        self.assertNotIn("allow_everything", raw.get("mcp", {}))

        # show and show --effective --json
        r = _run_cli(self.env, "config", "show")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(str(self.cfg_path), r.stdout)
        self.assertIn("allow_approval", r.stdout)
        self.assertIn("false", r.stdout)

        r = _run_cli(self.env, "config", "show", "--effective", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        shown = json.loads(r.stdout)
        self.assertEqual(shown["allowed_roots"], [str(root_b.resolve())])
        self.assertEqual(shown["mcp"]["allow_analytics_read"], False)

    def test_recovery_flow_scan_blocked_then_add_root_then_scan_succeeds(self):
        project = self.tmp / "project_docs"
        project.mkdir()
        (project / "notes.txt").write_text("hello pcmcp", encoding="utf-8")

        # 1. Refused before root is added
        res = self._call_tool("swarm_scan", {"root": str(project)})
        self.assertTrue(res.get("isError"))
        self.assertIn(f"pcmcp config root add {project}", res["content"][0]["text"])

        # 2. Owner runs the suggested local CLI command
        r = _run_cli(self.env, "config", "root", "add", str(project))
        self.assertEqual(r.returncode, 0, r.stderr)

        # 3. Next MCP scan succeeds cleanly with dry-run counts
        res = self._call_tool("swarm_scan", {"root": str(project)})
        self.assertFalse(res.get("isError"), res)
        txt = res["content"][0]["text"]
        self.assertIn("PROPOSED, awaiting owner approval", txt)
        self.assertIn("would_do", txt)

    def test_mcp_never_exposes_config_mutation_tools(self):
        tool_names = {t["name"] for t in mcp_server.TOOLS}
        for forbidden in ("config", "pcmcp_config", "set_gate", "add_root", "remove_root"):
            self.assertNotIn(forbidden, tool_names)


if __name__ == "__main__":
    unittest.main()
