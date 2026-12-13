"""Regression tests for Windows cross-platform compatibility fixes (stdlib-only, runnable on POSIX)."""
from __future__ import annotations

import builtins
import json
import ntpath
import nturl2path
import os
import subprocess
import tempfile
import unittest
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

from pcmcp_swarm.analytics.connectors import filewatch
from pcmcp_swarm.bots import bot_e
from pcmcp_swarm.drive import runs
from pcmcp_swarm.screenshot import windows as win_screenshot
from pcmcp_swarm.util import sha256_file, to_posix_rel


class TestBotEWriteZip(unittest.TestCase):
    def test_write_zip_fsyncs_writable_handle_and_is_deterministic(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            f1 = root / "b.txt"
            f2 = root / "a.txt"
            f1.write_text("beta content\n", encoding="utf-8")
            f2.write_text("alpha content\n", encoding="utf-8")
            members = [("b.txt", str(f1)), ("a.txt", str(f2))]

            # Build reference archive directly to verify identical SHA-256 output.
            ref_zip = root / "ref.zip"
            with zipfile.ZipFile(ref_zip, "w", compression=zipfile.ZIP_DEFLATED) as z:
                for arcname, src in sorted(members):
                    info = zipfile.ZipInfo(arcname, date_time=bot_e.FIXED_TIME)
                    info.external_attr = 0o644 << 16
                    info.compress_type = zipfile.ZIP_DEFLATED
                    with open(src, "rb") as src_f:
                        z.writestr(info, src_f.read())

            dst_zip = root / "out.zip"
            fd_modes: dict[int, str] = {}
            fsynced_modes: list[str] = []
            real_open = builtins.open
            real_fsync = os.fsync

            def tracking_open(file, mode="r", *args, **kwargs):
                fh = real_open(file, mode, *args, **kwargs)
                fd_modes[fh.fileno()] = mode
                return fh

            def tracking_fsync(fd):
                fsynced_modes.append(fd_modes.get(fd, "<unknown>"))
                return real_fsync(fd)

            with mock.patch("builtins.open", side_effect=tracking_open), \
                    mock.patch.object(bot_e.os, "fsync", side_effect=tracking_fsync):
                bot_e._write_zip(dst_zip, members)

            self.assertEqual(fsynced_modes, ["wb"])
            self.assertEqual(sha256_file(dst_zip), sha256_file(ref_zip))
            with zipfile.ZipFile(dst_zip, "r") as z:
                self.assertEqual(z.namelist(), ["a.txt", "b.txt"])
                self.assertEqual(z.read("a.txt"), b"alpha content\n")
                self.assertEqual(z.read("b.txt"), b"beta content\n")


class TestDriveRunsTty(unittest.TestCase):
    def test_record_command_without_os_ttyname_writes_null_tty(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run1"
            run_dir.mkdir()
            glog = Path(td) / "global.jsonl"

            fake_stdin = mock.Mock()
            fake_stdin.isatty.return_value = True

            # Simulate Windows os module where os.ttyname does not exist.
            real_ttyname = getattr(os, "ttyname", None)
            with mock.patch.object(runs.sys, "stdin", fake_stdin), \
                    mock.patch.object(runs, "_parent_chain", return_value=[]):
                if real_ttyname is not None:
                    delattr(os, "ttyname")
                try:
                    rec = runs.record_command(run_dir, glog, "dry_run", ["pcmcp", "drive"], "tester")
                finally:
                    if real_ttyname is not None:
                        os.ttyname = real_ttyname

            self.assertIsNone(rec["tty"])
            lines = (run_dir / "commands.jsonl").read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 1)
            self.assertIn('"tty": null', lines[0])
            self.assertIsNone(json.loads(lines[0])["tty"])

    def test_record_command_ttyname_oserror_returns_none(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run2"
            run_dir.mkdir()
            glog = Path(td) / "global.jsonl"

            fake_stdin = mock.Mock()
            fake_stdin.isatty.return_value = True

            with mock.patch.object(runs.sys, "stdin", fake_stdin), \
                    mock.patch.object(runs.os, "ttyname", side_effect=OSError("not a tty"), create=True), \
                    mock.patch.object(runs, "_parent_chain", return_value=[]):
                rec = runs.record_command(run_dir, glog, "dry_run", ["pcmcp", "drive"], "tester")

            self.assertIsNone(rec["tty"])

    def test_record_command_ttyname_present_returns_device(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run3"
            run_dir.mkdir()
            glog = Path(td) / "global.jsonl"

            fake_stdin = mock.Mock()
            fake_stdin.isatty.return_value = True

            with mock.patch.object(runs.sys, "stdin", fake_stdin), \
                    mock.patch.object(runs.os, "ttyname", return_value="/dev/pts/0", create=True), \
                    mock.patch.object(runs, "_parent_chain", return_value=[]):
                rec = runs.record_command(run_dir, glog, "dry_run", ["pcmcp", "drive"], "tester")

            self.assertEqual(rec["tty"], "/dev/pts/0")


class TestFilewatchNormalizeWindows(unittest.TestCase):
    def _normalize_win(self, raw: str) -> str:
        with mock.patch.object(filewatch.os, "path", ntpath), \
                mock.patch.object(filewatch.os, "sep", "\\"), \
                mock.patch.object(urllib.request, "url2pathname", nturl2path.url2pathname):
            return filewatch.normalize_folder(raw)

    def test_windows_file_urls_and_unc_and_drive_roots(self):
        self.assertEqual(
            self._normalize_win("file:///C:/Users/me/My%20Folder"),
            r"C:\Users\me\My Folder",
        )
        self.assertEqual(
            self._normalize_win("file://localhost/C:/Users/me/My%20Folder"),
            r"C:\Users\me\My Folder",
        )
        self.assertEqual(
            self._normalize_win("file://server/share/My%20Folder"),
            r"\\server\share\My Folder",
        )
        self.assertEqual(self._normalize_win(r"C:\\"), "C:\\")
        self.assertEqual(self._normalize_win("C:\\"), "C:\\")
        self.assertEqual(self._normalize_win("C:/"), "C:\\")
        self.assertEqual(self._normalize_win("file:///C:/"), "C:\\")
        self.assertEqual(
            self._normalize_win(r'"C:\Users\me\My Folder\\"'),
            r"C:\Users\me\My Folder",
        )

    def test_no_env_var_expansion_and_posix_root_preserved(self):
        self.assertEqual(
            self._normalize_win(r"C:\Users\%USERNAME%\Docs"),
            r"C:\Users\%USERNAME%\Docs",
        )
        self.assertEqual(filewatch.normalize_folder("/"), "/")
        self.assertEqual(filewatch.normalize_folder(""), "")


class TestUtilToPosixRel(unittest.TestCase):
    def test_normal_relative_path(self):
        self.assertEqual(to_posix_rel("/tmp/root/sub/file.txt", "/tmp/root"), "sub/file.txt")

    def test_cross_drive_value_error_falls_back_to_posix_abspath(self):
        with mock.patch("pcmcp_swarm.util.os.path.relpath", side_effect=ValueError("path is on mount 'D:', start on mount 'C:'")):
            res = to_posix_rel("/tmp/other/file.txt", "/var/root")
        self.assertEqual(res, Path(os.path.abspath("/tmp/other/file.txt")).as_posix())
        self.assertTrue(res.endswith("/tmp/other/file.txt"))
        self.assertNotIn("\\", res)


class TestWindowsScreenshot(unittest.TestCase):
    def test_full_capture_powershell_script(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs))
            return subprocess.CompletedProcess(cmd, 0)

        with mock.patch.object(win_screenshot.subprocess, "run", side_effect=fake_run):
            win_screenshot.capture({"type": "full"}, r"C:\Users\O'Brien\shot.png")

        self.assertEqual(len(calls), 1)
        cmd, kwargs = calls[0]
        self.assertEqual(cmd[:3], ["powershell", "-NoProfile", "-Command"])
        self.assertTrue(kwargs.get("check"))
        self.assertEqual(kwargs.get("timeout"), 30)

        ps = cmd[3]
        self.assertTrue(ps.startswith("$ErrorActionPreference = 'Stop';"))
        self.assertIn("user32.dll", ps)
        self.assertIn("SetProcessDPIAware()", ps)
        self.assertIn("PrimaryScreen.Bounds", ps)
        self.assertLess(ps.index("SetProcessDPIAware()"), ps.index("PrimaryScreen.Bounds"))
        self.assertIn("$g.Dispose()", ps)
        self.assertIn("$bmp.Dispose()", ps)
        self.assertIn(r"C:\Users\O''Brien\shot.png", ps)

    def test_region_capture_powershell_script(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs))
            return subprocess.CompletedProcess(cmd, 0)

        with mock.patch.object(win_screenshot.subprocess, "run", side_effect=fake_run):
            win_screenshot.capture({"type": "region", "x": 10, "y": 20, "w": 300, "h": 200}, r"C:\tmp\r.png")

        ps = calls[0][0][3]
        self.assertTrue(ps.startswith("$ErrorActionPreference = 'Stop';"))
        self.assertIn("SetProcessDPIAware()", ps)
        self.assertIn("System.Drawing.Rectangle(10,20,300,200)", ps)
        self.assertNotIn("PrimaryScreen.Bounds", ps)
        self.assertIn("$g.Dispose()", ps)
        self.assertIn("$bmp.Dispose()", ps)


if __name__ == "__main__":
    unittest.main()
