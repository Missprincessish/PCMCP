"""Regression tests verifying cross-platform guards when POSIX-only APIs are absent (Windows)."""
from __future__ import annotations

import importlib
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch


class _OsWithoutAttr:
    """Proxy around `os` that hides specified POSIX-only attributes (e.g. ttyname, geteuid)."""

    def __init__(self, hidden: set[str], overrides: dict | None = None):
        self._hidden = hidden
        self._overrides = overrides or {}

    def __getattr__(self, name: str):
        if name in self._hidden:
            raise AttributeError(f"module 'os' has no attribute {name!r}")
        if name in self._overrides:
            return self._overrides[name]
        return getattr(os, name)


class WindowsPortabilityTests(unittest.TestCase):
    def test_record_command_guards_missing_os_ttyname(self):
        from pcmcp_swarm.drive import runs

        fake_os = _OsWithoutAttr({"ttyname"})

        class _FakeStdin:
            def isatty(self):
                return True

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            with patch.object(runs, "os", fake_os), patch.object(runs.sys, "stdin", _FakeStdin()):
                rec = runs.record_command(tmp, tmp / "global.jsonl", "status", ["pcmcp", "status"], "test")
            self.assertIsNone(rec["tty"])
            self.assertEqual(rec["mode"], "status")

    def test_test_folders_imports_without_os_geteuid(self):
        import tests.test_folders as tf

        fake_os = _OsWithoutAttr({"geteuid"}, overrides={"name": "nt"})
        with patch.dict(sys.modules, {"os": fake_os}):
            reloaded = importlib.reload(tf)
            self.assertTrue(getattr(reloaded.Paths.test_permission_denied_reason, "__unittest_skip__", False))
        # Restore normal module state after reload test.
        importlib.reload(tf)

    def test_analytics_selftest_interactive_token_check_without_pty(self):
        from pcmcp_swarm import config as config_mod
        from pcmcp_swarm.analytics import selftest as analytics_selftest

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cfg = config_mod.defaults(tmp)
            paths = config_mod.data_paths(cfg)
            with patch.dict(sys.modules, {"pty": None}), patch.object(os, "name", "nt"):
                ok, detail = analytics_selftest._check_interactive_token_output(cfg, paths)
            self.assertTrue(ok, detail)

    def test_drive_selftest_imports_and_guards_without_pty(self):
        with patch.dict(sys.modules, {"pty": None}):
            import pcmcp_swarm.drive.selftest as drive_selftest
            reloaded = importlib.reload(drive_selftest)
            with self.assertRaisesRegex(RuntimeError, "POSIX pty|Windows"):
                reloaded.approve_tty({"PCMCP_TEST_TMP": tempfile.gettempdir()}, Path("cfg.json"), "abcd1234", Path("p.json"), [])

    def test_drive_selftest_approve_tty_guarded_on_nt(self):
        from pcmcp_swarm.drive import selftest as drive_selftest

        with patch.object(drive_selftest.os, "name", "nt"):
            with self.assertRaisesRegex(RuntimeError, "Windows"):
                drive_selftest.approve_tty({"PCMCP_TEST_TMP": tempfile.gettempdir()}, Path("cfg.json"), "abcd1234", Path("p.json"), [])

    def test_port_holder_uses_netstat_and_powershell_on_windows(self):
        import subprocess
        from pcmcp_swarm.analytics import api

        netstat_out = (
            "  Proto  Local Address          Foreign Address        State           PID\n"
            "  TCP    127.0.0.1:18765        0.0.0.0:0              LISTENING       4321\n"
        )

        def fake_run(cmd, *args, **kwargs):
            if cmd[0] == "netstat":
                return subprocess.CompletedProcess(cmd, 0, stdout=netstat_out, stderr="")
            if cmd[0] == "powershell":
                return subprocess.CompletedProcess(cmd, 0, stdout="C:\\Python312\\python.exe -m pcmcp_swarm analytics serve\n", stderr="")
            raise AssertionError(f"Unexpected command on Windows: {cmd}")

        with patch.object(os, "name", "nt"), \
                patch("subprocess.run", side_effect=fake_run), \
                patch("urllib.request.urlopen", side_effect=OSError("refused")):
            h = api.port_holder(18765)
        self.assertIsNotNone(h)
        self.assertEqual(h["pid"], 4321)
        self.assertTrue(h["pcmcp"])

        def fake_run_other(cmd, *args, **kwargs):
            if cmd[0] == "netstat":
                return subprocess.CompletedProcess(cmd, 0, stdout=netstat_out, stderr="")
            if cmd[0] == "powershell":
                return subprocess.CompletedProcess(cmd, 0, stdout="C:\\Program Files\\Other\\app.exe\n", stderr="")
            raise AssertionError(f"Unexpected command on Windows: {cmd}")

        with patch.object(os, "name", "nt"), \
                patch("subprocess.run", side_effect=fake_run_other), \
                patch("urllib.request.urlopen", side_effect=OSError("refused")):
            h2 = api.port_holder(18765)
        self.assertIsNotNone(h2)
        self.assertEqual(h2["pid"], 4321)
        self.assertFalse(h2["pcmcp"])


if __name__ == "__main__":
    unittest.main()
