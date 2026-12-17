"""Tests for actionable MCP gate refusal messages and secret safety."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pcmcp_swarm import config as config_mod
from pcmcp_swarm import mcp_server, plans as plans_mod, registry as reg_mod, scanner
from pcmcp_swarm.util import atomic_write_json


class McpGateRefusalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pcmcp_mcp_refusal_"))
        self.allowed_dir = self.tmp / "approved"
        self.allowed_dir.mkdir()
        (self.allowed_dir / "note.txt").write_text("hello", encoding="utf-8")
        self.outside_dir = self.tmp / "outside"
        self.outside_dir.mkdir()

        self.secret_trigger = "SUPER-SECRET-DOORBELL-TRIGGER-999"
        self.secret_checkin = "SUPER-SECRET-CHECKIN-TOKEN-888"
        self.secret_file = self.tmp / "checkin_secret"
        self.secret_file.write_text(self.secret_checkin, encoding="utf-8")

        self.cfg_path = self.tmp / "config.json"
        atomic_write_json(self.cfg_path, {
            "data_dir": str(self.tmp / "data"),
            "allowed_roots": [os.path.realpath(self.allowed_dir)],
            "doorbell": {"trigger": self.secret_trigger},
            "checkin": {"secret": {"type": "file", "path": str(self.secret_file)}},
            "mcp": {
                "allow_real_execution": False,
                "allow_approval": False,
                "allow_screenshots": False,
                "allow_analytics_read": False,
            },
        })

        self.orig_env = os.environ.get("PCMCP_CONFIG")
        os.environ["PCMCP_CONFIG"] = str(self.cfg_path)

        cfg = config_mod.load(str(self.cfg_path))
        paths = config_mod.data_paths(cfg)
        for p in (paths["plans"], paths["journal"], paths["health"], paths["quarantine"], paths["screenshots"]):
            p.mkdir(parents=True, exist_ok=True)
        reg = reg_mod.build(cfg["fleet"])
        atomic_write_json(paths["registry"], reg)
        plan, _ = scanner.build_plan(os.path.realpath(self.allowed_dir), cfg, reg, {"kind": "test"})
        plans_mod.save(paths, plan)
        self.plan_hash = plan["plan_hash"]

    def tearDown(self):
        if self.orig_env is None:
            os.environ.pop("PCMCP_CONFIG", None)
        else:
            os.environ["PCMCP_CONFIG"] = self.orig_env
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _call(self, name: str, arguments: dict | None = None) -> dict:
        resp = mcp_server.handle({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        })
        self.assertIsNotNone(resp)
        return resp["result"]

    def _assert_clean_refusal(self, result: dict) -> str:
        self.assertTrue(result.get("isError"), result)
        text = result["content"][0]["text"]
        self.assertTrue(text.startswith("REFUSED: "), text)
        self.assertNotIn("refused:", text[len("REFUSED: "):].lower(), text)
        self.assertNotIn(self.secret_trigger, text)
        self.assertNotIn(self.secret_checkin, text)
        self.assertNotIn(str(self.secret_file), text)
        return text

    def test_swarm_scan_outside_allowed_roots_lists_roots_and_cli_commands(self):
        res = self._call("swarm_scan", {"root": str(self.outside_dir)})
        text = self._assert_clean_refusal(res)
        outside_real = os.path.realpath(self.outside_dir)
        approved_real = os.path.realpath(self.allowed_dir)
        self.assertIn(str(self.cfg_path), text)
        self.assertIn("allowed_roots", text)
        self.assertIn(approved_real, text)
        self.assertIn(f"pcmcp init --allow-root {outside_real}", text)
        self.assertIn(f"python3 -m pcmcp_swarm init --allow-root {outside_real}", text)

    def test_swarm_scan_empty_allowed_roots_shows_none_configured(self):
        raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        raw["allowed_roots"] = []
        atomic_write_json(self.cfg_path, raw)

        res = self._call("swarm_scan", {"root": str(self.outside_dir)})
        text = self._assert_clean_refusal(res)
        self.assertIn(str(self.cfg_path), text)
        self.assertIn("none configured", text)
        self.assertNotIn("[]", text)

    def test_swarm_execute_for_real_refusal_has_recovery_guidance(self):
        res = self._call("swarm_execute", {"ref": self.plan_hash[:12], "for_real": True})
        text = self._assert_clean_refusal(res)
        self.assertIn("mcp.allow_real_execution", text)
        self.assertIn(str(self.cfg_path), text)
        self.assertIn('"mcp": {"allow_real_execution": true}', text)

    def test_swarm_approve_refusal_has_recovery_guidance(self):
        res = self._call("swarm_approve", {"ref": self.plan_hash[:12]})
        text = self._assert_clean_refusal(res)
        self.assertIn("mcp.allow_approval", text)
        self.assertIn(str(self.cfg_path), text)
        self.assertIn('"mcp": {"allow_approval": true}', text)

    def test_swarm_screenshot_refusal_has_recovery_guidance(self):
        res = self._call("swarm_screenshot", {"target": "full"})
        text = self._assert_clean_refusal(res)
        self.assertIn("mcp.allow_screenshots", text)
        self.assertIn(str(self.cfg_path), text)
        self.assertIn('"mcp": {"allow_screenshots": true}', text)

    def test_swarm_screenshot_bad_app_name_has_single_refused_prefix(self):
        raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        raw["mcp"]["allow_screenshots"] = True
        atomic_write_json(self.cfg_path, raw)

        res = self._call("swarm_screenshot", {"target": "app", "name": "-e"})
        text = self._assert_clean_refusal(res)
        self.assertIn("REFUSED: ", text)

    def test_analytics_summary_refusal_has_recovery_guidance(self):
        res = self._call("analytics_summary")
        text = self._assert_clean_refusal(res)
        self.assertIn("mcp.allow_analytics_read", text)
        self.assertIn(str(self.cfg_path), text)
        self.assertIn('"mcp": {"allow_analytics_read": true}', text)

    def test_missing_cfg_path_falls_back_to_config_path(self):
        with self.assertRaises(mcp_server.Gate) as cm:
            mcp_server._require({}, "allow_screenshots")
        msg = str(cm.exception)
        self.assertNotIn("refused:", msg.lower())
        self.assertIn(str(config_mod.config_path()), msg)
        self.assertIn("mcp.allow_screenshots", msg)
        self.assertIn('"mcp": {"allow_screenshots": true}', msg)

    def test_handle_strips_accidental_leading_refused_prefix(self):
        def fake_tool(_args):
            raise mcp_server.Gate("refused: custom gate failure")

        with mock.patch.dict(mcp_server.HANDLERS, {"swarm_status": (fake_tool, {})}):
            res = self._call("swarm_status")
        text = self._assert_clean_refusal(res)
        self.assertEqual(text, "REFUSED: custom gate failure")


if __name__ == "__main__":
    unittest.main()
