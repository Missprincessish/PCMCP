"""Regression tests for filesystem, plan rendering, config, and CLI sign edge inputs."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pcmcp_swarm import __main__ as cli_mod
from pcmcp_swarm import config as config_mod
from pcmcp_swarm import plans as plans_mod
from pcmcp_swarm import registry as reg_mod
from pcmcp_swarm import scanner


def _is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


class ScannerAndPlanEdgeInputsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pcmcp_edge_"))
        self.root = self.tmp / "root"
        self.root.mkdir()
        self.cfg = config_mod.defaults(self.tmp)
        self.reg = reg_mod.build(self.cfg["fleet"])

    def tearDown(self):
        for p in self.tmp.rglob("*"):
            try:
                if p.is_dir():
                    os.chmod(p, 0o755)
                elif not p.is_symlink():
                    os.chmod(p, 0o644)
            except OSError:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    @unittest.skipIf(os.name == "nt" or _is_root(), "POSIX chmod 000 does not restrict reads on Windows or as root")
    def test_discover_skips_unreadable_file(self):
        readable = self.root / "ok.txt"
        readable.write_text("hello", encoding="utf-8")
        unreadable = self.root / "secret.txt"
        unreadable.write_text("nope", encoding="utf-8")
        os.chmod(unreadable, 0o000)

        files = scanner.discover(self.root, self.cfg["scan"])
        self.assertEqual([f["rel"] for f in files], ["ok.txt"])

        plan, classification = scanner.build_plan(str(self.root), self.cfg, self.reg, {"kind": "test"})
        self.assertEqual(plan["body"]["summary"]["files_scanned"], 1)
        self.assertEqual([c["rel"] for c in classification], ["ok.txt"])

    def test_zero_byte_files_are_not_scheduled_for_duplicate_deletion(self):
        (self.root / "pkg_a").mkdir()
        (self.root / "pkg_b").mkdir()
        (self.root / "pkg_a" / "__init__.py").write_bytes(b"")
        (self.root / "pkg_b" / "__init__.py").write_bytes(b"")
        (self.root / "dup1.txt").write_bytes(b"same content")
        (self.root / "dup2.txt").write_bytes(b"same content")

        plan, classification = scanner.build_plan(str(self.root), self.cfg, self.reg, {"kind": "test"})
        summary = plan["body"]["summary"]
        self.assertEqual(summary["files_scanned"], 4)
        self.assertEqual(summary["duplicates"], 1)

        delete_ops = [op for op in plan["body"]["operations"] if op["action"] == "delete"]
        self.assertEqual(len(delete_ops), 1)
        self.assertTrue(delete_ops[0]["params"]["path"].endswith("dup2.txt"))

        by_rel = {c["rel"]: c for c in classification}
        self.assertEqual(by_rel["pkg_a/__init__.py"]["decision"], "organize into Code")
        self.assertEqual(by_rel["pkg_b/__init__.py"]["decision"], "organize into Code")
        self.assertEqual(by_rel["dup2.txt"]["decision"], "duplicate of dup1.txt")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "os.mkfifo is not available on this platform")
    def test_discover_and_build_plan_skip_fifos(self):
        normal = self.root / "note.txt"
        normal.write_text("regular file", encoding="utf-8")
        os.mkfifo(self.root / "pipe_a")
        os.mkfifo(self.root / "pipe_b")

        files = scanner.discover(self.root, self.cfg["scan"])
        self.assertEqual([f["rel"] for f in files], ["note.txt"])

        plan, _ = scanner.build_plan(str(self.root), self.cfg, self.reg, {"kind": "test"})
        rendered = plans_mod.render(plan)
        self.assertIn("note.txt", rendered)
        self.assertNotIn("pipe_a", rendered)
        self.assertNotIn("pipe_b", rendered)

    def test_plans_render_handles_none_or_missing_expect_sha256(self):
        ops = [
            {"op_id": "abc123-00000", "bot": "C", "action": "delete", "letter": "C",
             "params": {"path": "/tmp/a.txt", "expect_sha256": None}},
            {"op_id": "abc123-00001", "bot": "C", "action": "delete", "letter": "C",
             "params": {"path": "/tmp/b.txt"}},
            {"op_id": "abc123-00002", "bot": "C", "action": "delete", "letter": "C",
             "params": {"path": "/tmp/c.txt", "expect_sha256": "0123456789abcdef0123456789abcdef"}},
        ]
        plan = plans_mod.make("/tmp", ops, {"kind": "test"})
        rendered = plans_mod.render(plan)
        self.assertIn("/tmp/a.txt  (staged to quarantine, sha256 unknown)", rendered)
        self.assertIn("/tmp/b.txt  (staged to quarantine, sha256 unknown)", rendered)
        self.assertIn("/tmp/c.txt  (staged to quarantine, sha256 0123456789ab…)", rendered)


class ConfigAndSignEdgeInputsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pcmcp_cli_edge_"))
        self.repo_root = str(Path(cli_mod.__file__).resolve().parents[1])

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess:
        env = dict(os.environ, DO_NOT_TRACK="1")
        return subprocess.run(
            [sys.executable, "-m", "pcmcp_swarm", *args],
            capture_output=True,
            text=True,
            env=env,
            cwd=self.repo_root,
            timeout=30,
        )

    def test_config_load_and_merge_reject_non_dict_json(self):
        for payload in ("[]", '"hello"', "123", "null", "true"):
            cfg_file = self.tmp / "config.json"
            cfg_file.write_text(payload, encoding="utf-8")
            with self.assertRaises(ValueError):
                config_mod.load(str(cfg_file))

        base = config_mod.defaults(self.tmp)
        for bad in ([], "hello", 123, True):
            with self.assertRaises(ValueError):
                config_mod._merge(base, bad)

    def test_cli_init_and_status_reject_non_dict_config_cleanly(self):
        cfg_file = self.tmp / "bad_config.json"
        cfg_file.write_text("[]", encoding="utf-8")

        res_init = self._run_cli("--config", str(cfg_file), "init")
        self.assertNotEqual(res_init.returncode, 0)
        self.assertIn("error:", res_init.stderr)
        self.assertNotIn("Traceback", res_init.stderr)

        res_status = self._run_cli("--config", str(cfg_file), "status")
        self.assertNotEqual(res_status.returncode, 0)
        self.assertIn("error:", res_status.stderr)
        self.assertNotIn("Traceback", res_status.stderr)

    def test_cli_sign_rejects_missing_file_non_dict_and_missing_batch_id(self):
        cfg_file = self.tmp / "config.json"
        res_init = self._run_cli("--config", str(cfg_file), "init")
        self.assertEqual(res_init.returncode, 0, res_init.stderr)

        missing = self.tmp / "does_not_exist.json"
        r_missing = self._run_cli("--config", str(cfg_file), "sign", str(missing))
        self.assertNotEqual(r_missing.returncode, 0)
        self.assertIn("error:", r_missing.stderr)
        self.assertNotIn("Traceback", r_missing.stderr)

        empty_obj = self.tmp / "empty.json"
        empty_obj.write_text("{}", encoding="utf-8")
        r_empty = self._run_cli("--config", str(cfg_file), "sign", str(empty_obj))
        self.assertNotEqual(r_empty.returncode, 0)
        self.assertIn("batch_id", r_empty.stderr)
        self.assertNotIn("Traceback", r_empty.stderr)

        list_json = self.tmp / "list.json"
        list_json.write_text("[]", encoding="utf-8")
        r_list = self._run_cli("--config", str(cfg_file), "sign", str(list_json))
        self.assertNotEqual(r_list.returncode, 0)
        self.assertIn("JSON object", r_list.stderr)
        self.assertNotIn("Traceback", r_list.stderr)

        valid_batch = self.tmp / "valid.json"
        valid_batch.write_text(json.dumps({"batch_id": "b-001", "operations": []}), encoding="utf-8")
        out_file = self.tmp / "signed.json"
        r_ok = self._run_cli("--config", str(cfg_file), "sign", str(valid_batch), "--out", str(out_file))
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        self.assertTrue(out_file.exists())


if __name__ == "__main__":
    unittest.main()
