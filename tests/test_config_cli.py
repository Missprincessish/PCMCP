"""Unit tests for typed config CLI, explicit mcp defaults, and config doctor."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pcmcp_swarm import config as config_mod
from pcmcp_swarm import mcp_server

REPO_ROOT = Path(__file__).resolve().parent.parent


class ConfigCLITests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pcmcp_cfg_test_")
        self.tmp = Path(self._tmp.name)
        self.cfg_path = self.tmp / "config.json"
        self.env = os.environ.copy()
        self.env["PCMCP_CONFIG"] = str(self.cfg_path)
        self.env["PCMCP_NO_REAL_REPORTS"] = "1"
        self.env["DO_NOT_TRACK"] = "1"

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "pcmcp_swarm", *args],
            capture_output=True,
            text=True,
            env=self.env,
            cwd=str(REPO_ROOT),
        )

    def test_defaults_include_explicit_mcp_gates_false(self):
        d = config_mod.defaults(self.tmp)
        self.assertIn("mcp", d)
        self.assertEqual(
            d["mcp"],
            {
                "allow_real_execution": False,
                "allow_approval": False,
                "allow_screenshots": False,
                "allow_analytics_read": False,
            },
        )

    def test_init_and_config_show_surface_mcp_gates_and_mask_trigger(self):
        r = self._run("init")
        self.assertEqual(r.returncode, 0, r.stderr)
        for gate in ("allow_real_execution=false", "allow_approval=false", "allow_screenshots=false", "allow_analytics_read=false"):
            self.assertIn(gate, r.stdout)

        # Set a real trigger and verify config show masks it by default
        secret_trigger = "ultra-secret-doorbell-phrase-999"
        r_set = self._run("config", "set", "doorbell.trigger", secret_trigger)
        self.assertEqual(r_set.returncode, 0, r_set.stderr)
        self.assertNotIn(secret_trigger, r_set.stdout)

        r_show = self._run("config", "show")
        self.assertEqual(r_show.returncode, 0, r_show.stderr)
        self.assertNotIn(secret_trigger, r_show.stdout)
        self.assertIn("***", r_show.stdout)
        for gate in ("allow_real_execution", "allow_approval", "allow_screenshots", "allow_analytics_read"):
            self.assertIn(gate, r_show.stdout)

        # --effective --json masks trigger unless --show-secrets is passed
        r_eff = self._run("config", "show", "--effective", "--json")
        self.assertEqual(r_eff.returncode, 0, r_eff.stderr)
        eff = json.loads(r_eff.stdout)
        self.assertNotIn("_path", eff)
        self.assertEqual(eff["doorbell"]["trigger"], "***")
        self.assertEqual(eff["mcp"]["allow_screenshots"], False)

        r_rev = self._run("config", "show", "--effective", "--json", "--show-secrets")
        self.assertEqual(r_rev.returncode, 0, r_rev.stderr)
        self.assertEqual(json.loads(r_rev.stdout)["doorbell"]["trigger"], secret_trigger)

        # Sparse overrides --json only contains user overrides, not all defaults
        r_raw = self._run("config", "show", "--json")
        self.assertEqual(r_raw.returncode, 0, r_raw.stderr)
        raw = json.loads(r_raw.stdout)
        self.assertNotIn("scan", raw)
        self.assertEqual(raw["doorbell"]["trigger"], "***")

    def test_gate_list_enable_disable_and_unknown_gate(self):
        r = self._run("config", "gate", "list", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        gates = json.loads(r.stdout)
        self.assertEqual(
            gates,
            {
                "allow_real_execution": False,
                "allow_approval": False,
                "allow_screenshots": False,
                "allow_analytics_read": False,
            },
        )

        # Enable allow_screenshots
        r_en = self._run("config", "gate", "enable", "allow_screenshots")
        self.assertEqual(r_en.returncode, 0, r_en.stderr)
        self.assertIn("MCP clients cannot change", r_en.stdout)
        on_disk = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(on_disk, {"mcp": {"allow_screenshots": True}})

        # Disable allow_screenshots
        r_dis = self._run("config", "gate", "disable", "allow_screenshots")
        self.assertEqual(r_dis.returncode, 0, r_dis.stderr)
        on_disk = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(on_disk, {"mcp": {"allow_screenshots": False}})

        # Unknown gate fails without modifying file
        before = self.cfg_path.read_text(encoding="utf-8")
        r_bad = self._run("config", "gate", "enable", "allow_world_domination")
        self.assertNotEqual(r_bad.returncode, 0)
        self.assertEqual(self.cfg_path.read_text(encoding="utf-8"), before)

    def test_root_add_remove_dedup_and_swarm_scan_enforcement(self):
        r_init = self._run("init")
        self.assertEqual(r_init.returncode, 0, r_init.stderr)

        folder = self.tmp / "workspace"
        folder.mkdir()
        (folder / "hello.txt").write_text("hi", encoding="utf-8")

        # Initially refused by swarm_scan
        prev_env = os.environ.get("PCMCP_CONFIG")
        os.environ["PCMCP_CONFIG"] = str(self.cfg_path)
        try:
            with self.assertRaises(mcp_server.Gate):
                mcp_server.tool_scan({"root": str(folder)})

            # Add root via CLI (twice with non-normalized path to test deduplication)
            r_add1 = self._run("config", "root", "add", str(folder))
            self.assertEqual(r_add1.returncode, 0, r_add1.stderr)
            r_add2 = self._run("config", "root", "add", str(folder / "."))
            self.assertEqual(r_add2.returncode, 0, r_add2.stderr)

            r_list = self._run("config", "root", "list", "--json")
            self.assertEqual(r_list.returncode, 0, r_list.stderr)
            roots = json.loads(r_list.stdout)
            self.assertEqual(roots, [str(folder.resolve())])

            # Immediately reflected in swarm_scan
            scan_out = mcp_server.tool_scan({"root": str(folder)})
            self.assertIn("PROPOSED, awaiting owner approval", scan_out)

            # Remove root via CLI
            r_rm = self._run("config", "root", "remove", str(folder))
            self.assertEqual(r_rm.returncode, 0, r_rm.stderr)
            self.assertEqual(json.loads(self._run("config", "root", "list", "--json").stdout), [])

            # Immediately refused again in swarm_scan
            with self.assertRaises(mcp_server.Gate):
                mcp_server.tool_scan({"root": str(folder)})

            # Removing non-existent root exits non-zero
            r_rm2 = self._run("config", "root", "remove", str(folder))
            self.assertNotEqual(r_rm2.returncode, 0)
        finally:
            if prev_env is None:
                os.environ.pop("PCMCP_CONFIG", None)
            else:
                os.environ["PCMCP_CONFIG"] = prev_env

    def test_get_and_set_validation_and_sparse_writes(self):
        # Valid typed sets
        self.assertEqual(self._run("config", "set", "doorbell.poll_seconds", "15").returncode, 0)
        self.assertEqual(self._run("config", "set", "health.slow_ratio", "0.75").returncode, 0)
        self.assertEqual(self._run("config", "set", "mcp.allow_approval", "true").returncode, 0)
        self.assertEqual(self._run("config", "set", "scan.archive_before", "2020-01-01").returncode, 0)
        self.assertEqual(self._run("config", "set", "doorbell.channels", '["local_spool", "gmail_imap"]').returncode, 0)

        self.assertEqual(self._run("config", "get", "doorbell.poll_seconds").stdout.strip(), "15")
        self.assertEqual(self._run("config", "get", "health.slow_ratio").stdout.strip(), "0.75")
        self.assertEqual(self._run("config", "get", "mcp.allow_approval").stdout.strip(), "true")
        self.assertEqual(self._run("config", "get", "scan.archive_before").stdout.strip(), "2020-01-01")

        # Nullable reset to null
        self.assertEqual(self._run("config", "set", "scan.archive_before", "null").returncode, 0)
        self.assertEqual(self._run("config", "get", "scan.archive_before").stdout.strip(), "null")

        # File remains sparse (does not contain untouched sections like drive or fleet)
        on_disk = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        self.assertNotIn("drive", on_disk)
        self.assertNotIn("fleet", on_disk)

        # Invalid key or wrong types must exit non-zero WITHOUT modifying the file
        before = self.cfg_path.read_text(encoding="utf-8")
        bad_cases = [
            ("nonexistent.key", "1"),
            ("doorbell.poll_seconds", "not-an-int"),
            ("doorbell.poll_seconds", "3.14"),
            ("doorbell.poll_seconds", "true"),
            ("health.slow_ratio", "nan"),
            ("mcp.allow_approval", "maybe"),
            ("doorbell.channels", "not-a-json-list"),
            ("doorbell.channels", "[1, 2]"),
            ("fleet", '{"Z": 1}'),
        ]
        for key, val in bad_cases:
            res = self._run("config", "set", key, val)
            self.assertNotEqual(res.returncode, 0, f"expected failure for {key}={val!r}")
            self.assertEqual(self.cfg_path.read_text(encoding="utf-8"), before)

    def test_malformed_json_error_in_load_and_doctor(self):
        # Write broken JSON with trailing comma on line 3
        self.cfg_path.write_text('{\n  "allowed_roots": [],\n}\n', encoding="utf-8")

        # config.load() raises descriptive ValueError with path, line, column, and doctor hint
        with self.assertRaises(ValueError) as ctx:
            config_mod.load(str(self.cfg_path))
        msg = str(ctx.exception)
        self.assertIn(str(self.cfg_path), msg)
        self.assertIn("line 3", msg)
        self.assertIn("column", msg)
        self.assertIn("config doctor", msg)

        # CLI status command reports error cleanly (no raw JSONDecodeError traceback)
        r_status = self._run("status")
        self.assertNotEqual(r_status.returncode, 0)
        combined = r_status.stdout + r_status.stderr
        self.assertIn(str(self.cfg_path), combined)
        self.assertIn("line 3", combined)
        self.assertIn("config doctor", combined)
        self.assertNotIn("Traceback", combined)

        # config doctor reports exact file path, line, column, and exits non-zero
        r_doc = self._run("config", "doctor")
        self.assertNotEqual(r_doc.returncode, 0)
        self.assertIn(str(self.cfg_path), r_doc.stdout)
        self.assertIn("line 3", r_doc.stdout)
        self.assertIn("column", r_doc.stdout)

        r_doc_json = self._run("config", "doctor", "--json")
        self.assertNotEqual(r_doc_json.returncode, 0)
        rep = json.loads(r_doc_json.stdout)
        self.assertFalse(rep["ok"])
        self.assertTrue(any("line 3" in e and str(self.cfg_path) in e for e in rep["errors"]))

    def test_doctor_warnings_for_change_me_and_missing_folder(self):
        missing_dir = self.tmp / "does_not_exist"
        self.cfg_path.write_text(
            json.dumps({"allowed_roots": [str(missing_dir)]}, indent=2),
            encoding="utf-8",
        )
        r = self._run("config", "doctor", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        rep = json.loads(r.stdout)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["errors"], [])
        self.assertTrue(any("CHANGE-ME" in w for w in rep["warnings"]))
        self.assertTrue(any(str(missing_dir) in w for w in rep["warnings"]))

        # Schema type violation causes doctor to exit non-zero
        self.cfg_path.write_text(
            json.dumps({"mcp": {"allow_screenshots": "yes"}, "doorbell": {"poll_seconds": "fast"}}),
            encoding="utf-8",
        )
        r_bad = self._run("config", "doctor", "--json")
        self.assertNotEqual(r_bad.returncode, 0)
        rep_bad = json.loads(r_bad.stdout)
        self.assertFalse(rep_bad["ok"])
        self.assertTrue(any("mcp.allow_screenshots" in e for e in rep_bad["errors"]))
        self.assertTrue(any("doorbell.poll_seconds" in e for e in rep_bad["errors"]))

    def test_mcp_server_exposes_no_config_mutation_tools(self):
        tool_names = {t["name"] for t in mcp_server.TOOLS}
        handler_names = set(mcp_server.HANDLERS)
        self.assertEqual(tool_names, handler_names)
        for name in tool_names:
            self.assertNotIn("config", name.lower())
            self.assertNotIn("gate", name.lower())
            self.assertNotIn("root", name.lower())


if __name__ == "__main__":
    unittest.main()
