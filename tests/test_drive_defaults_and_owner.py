"""Unit tests for packaged Drive defaults, OS-aware read-only tasks, and OS-aware owner pin verification."""
from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from pcmcp_swarm import config as config_mod
from pcmcp_swarm.drive import _testentry, cli as drive_cli, load_folder_map, owner, selftest, tasks
from pcmcp_swarm.drive.defaults import load_default_json


class TestPackagedDefaultsSanitized(unittest.TestCase):
    FORBIDDEN_STRINGS = (
        "angie",
        "instinct",
        "synomize",
        "synhumanity",
        "vectorverse",
        "legal proof",
        "/users/",
        "/library/",
    )

    def test_defaults_load_and_contain_no_private_data(self):
        for fname in ("folder-map.default.json", "text-tasks.default.json"):
            data = load_default_json(fname)
            self.assertIsInstance(data, dict)
            raw = json.dumps(data).lower()
            for token in self.FORBIDDEN_STRINGS:
                self.assertNotIn(token, raw, f"private token {token!r} leaked into {fname}")

    def test_folder_map_default_has_required_schema(self):
        fm = load_default_json("folder-map.default.json")
        self.assertIn("review_folder", fm)
        self.assertIsInstance(fm["folders"], list)
        self.assertTrue(len(fm["folders"]) > 0)
        self.assertIn(fm["review_folder"], {f["path"] for f in fm["folders"]})
        self.assertEqual(fm.get("never_move_rules"), [])


class TestFolderMapResolution(unittest.TestCase):
    def test_config_defaults_use_none_for_drive_templates(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = config_mod.defaults(Path(td))
            self.assertIsNone(cfg["drive"]["folder_map"])
            self.assertIsNone(cfg["drive"]["text_tasks"])

    def test_resolution_order_explicit_then_user_then_packaged(self):
        with tempfile.TemporaryDirectory() as td:
            fake_home = Path(td) / "home"
            fake_home.mkdir()
            with mock.patch("pcmcp_swarm.drive.Path.home", return_value=fake_home):
                # 1. Packaged default fallback
                fm = load_folder_map({"folder_map": None})
                self.assertEqual(fm["review_folder"], "Review")

                # 2. ~/.pcmcp/folder-map.json overrides packaged default
                user_dir = fake_home / ".pcmcp"
                user_dir.mkdir()
                user_map = {"review_folder": "UserReview", "folders": [{"path": "UserReview"}], "never_move_rules": []}
                (user_dir / "folder-map.json").write_text(json.dumps(user_map), encoding="utf-8")
                fm_user = load_folder_map({"folder_map": None})
                self.assertEqual(fm_user["review_folder"], "UserReview")

                # 3. Explicit drive.folder_map overrides ~/.pcmcp/folder-map.json
                explicit_path = Path(td) / "custom-folder-map.json"
                explicit_map = {"review_folder": "CustomReview", "folders": [{"path": "CustomReview"}], "never_move_rules": []}
                explicit_path.write_text(json.dumps(explicit_map), encoding="utf-8")
                fm_explicit = drive_cli._fmap({"folder_map": str(explicit_path)})
                self.assertEqual(fm_explicit["review_folder"], "CustomReview")

                # 4. Explicit missing path fails closed instead of silently falling back
                with self.assertRaises(FileNotFoundError):
                    load_folder_map({"folder_map": str(Path(td) / "does-not-exist.json")})


class TestTasksResolutionAndAllowlists(unittest.TestCase):
    def test_packaged_defaults_load_cleanly_on_all_platforms(self):
        with tempfile.TemporaryDirectory() as td:
            fake_home = Path(td) / "home"
            fake_home.mkdir()
            with mock.patch("pcmcp_swarm.drive.tasks.Path.home", return_value=fake_home):
                linux_res = tasks.load(platform="linux")
                self.assertEqual(linux_res["problems"], [])
                self.assertIn("uptime", linux_res["tasks"])
                self.assertIn("disk_space", linux_res["tasks"])
                self.assertIn("memory", linux_res["tasks"])

                darwin_res = tasks.load(platform="darwin")
                self.assertEqual(darwin_res["problems"], [])
                self.assertIn("uptime", darwin_res["tasks"])
                self.assertIn("disk_space", darwin_res["tasks"])
                self.assertEqual(darwin_res["tasks"]["system_info"]["argv"], ["/usr/bin/sw_vers"])

                win_res = tasks.load(platform="win32")
                self.assertEqual(win_res["problems"], [])
                self.assertIn("hostname", win_res["tasks"])
                self.assertIn("processes", win_res["tasks"])
                self.assertIn("network_info", win_res["tasks"])

    def test_resolution_order_explicit_then_user_then_packaged(self):
        with tempfile.TemporaryDirectory() as td:
            fake_home = Path(td) / "home"
            fake_home.mkdir()
            with mock.patch("pcmcp_swarm.drive.tasks.Path.home", return_value=fake_home):
                # User override
                user_dir = fake_home / ".pcmcp"
                user_dir.mkdir()
                user_tasks = {"tasks": [{"name": "custom_uptime", "argv": ["/usr/bin/uptime"]}]}
                (user_dir / "text-tasks.json").write_text(json.dumps(user_tasks), encoding="utf-8")
                res_user = tasks.load(platform="linux")
                self.assertEqual(list(res_user["tasks"].keys()), ["custom_uptime"])

                # Explicit dcfg["text_tasks"] overrides user override
                explicit_file = Path(td) / "explicit-tasks.json"
                explicit_tasks = {"tasks": [{"name": "explicit_df", "argv": ["/bin/df", "-h"]}]}
                explicit_file.write_text(json.dumps(explicit_tasks), encoding="utf-8")
                res_exp = tasks.load(dcfg={"text_tasks": str(explicit_file)}, platform="linux")
                self.assertEqual(list(res_exp["tasks"].keys()), ["explicit_df"])

    def test_check_task_rejects_write_programs_subcommands_and_shell_chars(self):
        # Linux
        self.assertIsNone(tasks.check_task({"name": "ok_df", "argv": ["/bin/df", "-h"]}, platform="linux"))
        self.assertIsNone(tasks.check_task({"name": "ok_sc", "argv": ["/usr/bin/systemctl", "status"]}, platform="linux"))
        self.assertIsNotNone(tasks.check_task({"name": "bad_rm", "argv": ["/bin/rm", "-rf", "/"]}, platform="linux"))
        self.assertIsNotNone(tasks.check_task({"name": "bad_sc", "argv": ["/usr/bin/systemctl", "restart", "sshd"]}, platform="linux"))
        self.assertIsNotNone(tasks.check_task({"name": "bad_sh", "argv": ["/bin/ls", "a;rm"]}, platform="linux"))

        # macOS
        self.assertIsNone(tasks.check_task({"name": "ok_pm", "argv": ["/usr/bin/pmset", "-g"]}, platform="darwin"))
        self.assertIsNotNone(tasks.check_task({"name": "bad_pm", "argv": ["/usr/bin/pmset", "sleepnow"]}, platform="darwin"))

        # Windows
        self.assertIsNone(tasks.check_task({"name": "ok_ip", "argv": [r"C:\Windows\System32\ipconfig.exe", "/all"]}, platform="win32"))
        self.assertIsNotNone(tasks.check_task({"name": "bad_ip", "argv": [r"C:\Windows\System32\ipconfig.exe", "/flushdns"]}, platform="win32"))
        self.assertIsNotNone(tasks.check_task({"name": "bad_cmd", "argv": [r"C:\Windows\System32\cmd.exe", "/c", "del"]}, platform="win32"))
        self.assertIsNotNone(tasks.check_task({"name": "bad_pipe", "argv": [r"C:\Windows\System32\hostname.exe", "|calc"]}, platform="win32"))


class TestOwnerPinCrossPlatform(unittest.TestCase):
    VALID_FP = "SHA256:47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU"

    def test_pin_location_is_fixed_per_os_and_ignores_config_and_env(self):
        env_overrides = {
            "ProgramData": r"C:\Temp\Attacker",
            "PCMCP_CONFIG": "/tmp/attacker.json",
            "PCMCP_TEST_PIN_FILE": "/tmp/attacker.pin",
        }
        fake_cfg = {"owner_pin": "/tmp/attacker.pin", "pin_path": "/tmp/attacker.pin"}
        with mock.patch.dict(os.environ, env_overrides, clear=False):
            with mock.patch.object(owner.sys, "platform", "darwin"):
                p, req = owner.pin_location()
                self.assertEqual(str(p), "/Library/Application Support/PCMCP/owner_key.pin")
                self.assertTrue(req)
                self.assertEqual(owner.pin_location(fake_cfg), (p, True))

            with mock.patch.object(owner.sys, "platform", "linux"):
                p, req = owner.pin_location()
                self.assertEqual(str(p), "/etc/pcmcp/owner_key.pin")
                self.assertTrue(req)
                self.assertEqual(owner.pin_location(fake_cfg), (p, True))

            with mock.patch.object(owner.sys, "platform", "win32"):
                p, req = owner.pin_location()
                self.assertEqual(str(p), r"C:\ProgramData\PCMCP\owner_key.pin")
                self.assertTrue(req)
                self.assertEqual(owner.pin_location(fake_cfg), (p, True))

    def test_testentry_loopback_override_refuses_real_drive(self):
        with mock.patch.dict(os.environ, {"PCMCP_TEST_PIN_FILE": "/tmp/test.pin"}, clear=False):
            with self.assertRaises(PermissionError):
                _testentry._test_pin_location({"api_base": "https://www.googleapis.com", "auth": "oauth"})
            with self.assertRaises(PermissionError):
                _testentry._test_pin_location({"api_base": "http://127.0.0.1:8799", "auth": "oauth"})
            p, need_root = _testentry._test_pin_location({"api_base": "http://127.0.0.1:8799", "auth": "none"})
            self.assertEqual(p, Path("/tmp/test.pin"))
            self.assertFalse(need_root)

    def test_read_pin_posix_permissions(self):
        with tempfile.TemporaryDirectory() as td:
            pin_file = Path(td) / "owner_key.pin"
            pin_file.write_text(self.VALID_FP + "\n", encoding="utf-8")

            root_file_stat = SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o644)
            root_dir_stat = SimpleNamespace(st_uid=0, st_mode=stat.S_IFDIR | 0o755)
            group_writable_stat = SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o664)
            world_writable_stat = SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o646)
            non_root_stat = SimpleNamespace(st_uid=1000, st_mode=stat.S_IFREG | 0o644)

            def make_stat(file_stat, dir_stat):
                def _fake_stat(self_path, *args, **kwargs):
                    if self_path == pin_file:
                        return file_stat
                    if self_path == pin_file.parent:
                        return dir_stat
                    return os.stat(self_path, *args, **kwargs)
                return _fake_stat

            with mock.patch.object(owner.sys, "platform", "linux"), \
                    mock.patch.object(owner, "pin_location", return_value=(pin_file, True)):
                with mock.patch.object(Path, "stat", autospec=True, side_effect=make_stat(root_file_stat, root_dir_stat)):
                    self.assertEqual(owner.read_pin({}), self.VALID_FP)

                with mock.patch.object(Path, "stat", autospec=True, side_effect=make_stat(group_writable_stat, root_dir_stat)):
                    with self.assertRaises(PermissionError):
                        owner.read_pin({})

                with mock.patch.object(Path, "stat", autospec=True, side_effect=make_stat(world_writable_stat, root_dir_stat)):
                    with self.assertRaises(PermissionError):
                        owner.read_pin({})

                with mock.patch.object(Path, "stat", autospec=True, side_effect=make_stat(non_root_stat, root_dir_stat)):
                    with self.assertRaises(PermissionError):
                        owner.read_pin({})

    def test_read_pin_windows_icacls_verification(self):
        with tempfile.TemporaryDirectory() as td:
            pin_file = Path(td) / "owner_key.pin"
            pin_file.write_text(self.VALID_FP + "\n", encoding="utf-8")

            good_acl = (
                f"{pin_file} NT AUTHORITY\\SYSTEM:(F)\n"
                "             BUILTIN\\Administrators:(F)\n"
                "             BUILTIN\\Users:(R)\n\n"
                "Successfully processed 1 files; Failed processing 0 files\n"
            )
            good_dir_acl = (
                f"{pin_file.parent} NT AUTHORITY\\SYSTEM:(OI)(CI)(F)\n"
                "                    BUILTIN\\Administrators:(OI)(CI)(F)\n"
                "                    BUILTIN\\Users:(I)(OI)(CI)(RX)\n\n"
                "Successfully processed 1 files; Failed processing 0 files\n"
            )
            bad_users_write_acl = (
                f"{pin_file} NT AUTHORITY\\SYSTEM:(F)\n"
                "             BUILTIN\\Administrators:(F)\n"
                "             BUILTIN\\Users:(M)\n\n"
                "Successfully processed 1 files; Failed processing 0 files\n"
            )
            no_admin_acl = (
                f"{pin_file} BUILTIN\\Users:(R)\n\n"
                "Successfully processed 1 files; Failed processing 0 files\n"
            )

            with mock.patch.object(owner.sys, "platform", "win32"), \
                    mock.patch.object(owner, "pin_location", return_value=(pin_file, True)):
                # Valid admin-only write ACLs pass
                with mock.patch.object(
                    owner.subprocess,
                    "run",
                    side_effect=[
                        subprocess.CompletedProcess(["icacls"], 0, stdout=good_acl, stderr=""),
                        subprocess.CompletedProcess(["icacls"], 0, stdout=good_dir_acl, stderr=""),
                    ],
                ):
                    self.assertEqual(owner.read_pin({}), self.VALID_FP)

                # Non-admin write/modify permission refused
                with mock.patch.object(
                    owner.subprocess,
                    "run",
                    return_value=subprocess.CompletedProcess(["icacls"], 0, stdout=bad_users_write_acl, stderr=""),
                ):
                    with self.assertRaises(PermissionError):
                        owner.read_pin({})

                # Missing admin ACE fails closed
                with mock.patch.object(
                    owner.subprocess,
                    "run",
                    return_value=subprocess.CompletedProcess(["icacls"], 0, stdout=no_admin_acl, stderr=""),
                ):
                    with self.assertRaises(PermissionError):
                        owner.read_pin({})

                # Nonzero icacls exit fails closed
                with mock.patch.object(
                    owner.subprocess,
                    "run",
                    return_value=subprocess.CompletedProcess(["icacls"], 5, stdout="", stderr="Access is denied."),
                ):
                    with self.assertRaises(PermissionError):
                        owner.read_pin({})

                # Missing icacls binary fails closed
                with mock.patch.object(owner.subprocess, "run", side_effect=FileNotFoundError("icacls")):
                    with self.assertRaises(PermissionError):
                        owner.read_pin({})

    def test_pin_instructions_and_setup_print_os_specific_commands(self):
        mac = owner.pin_instructions(self.VALID_FP, platform="darwin")
        self.assertIn("root:wheel", mac)
        self.assertIn("/Library/Application Support/PCMCP/owner_key.pin", mac)

        lin = owner.pin_instructions(self.VALID_FP, platform="linux")
        self.assertIn("root:root", lin)
        self.assertIn("/etc/pcmcp/owner_key.pin", lin)

        win = owner.pin_instructions(self.VALID_FP, platform="win32")
        self.assertIn("icacls", win)
        self.assertIn(r"C:\ProgramData\PCMCP\owner_key.pin", win)

        # Verify setup() prints OS-appropriate instructions
        with tempfile.TemporaryDirectory() as td:
            key = Path(td) / "owner_key"
            allowed = Path(td) / "allowed_signers"
            dcfg = {"owner_key": str(key), "owner_allowed_signers": str(allowed)}

            def fake_keygen(cmd, **kw):
                key.write_text("private", encoding="utf-8")
                Path(str(key) + ".pub").write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest pcmcp-owner\n", encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0)

            buf = io.StringIO()
            with mock.patch.object(owner.sys, "platform", "linux"), \
                    mock.patch.object(owner.subprocess, "run", side_effect=fake_keygen), \
                    mock.patch.object(owner, "has_passphrase", return_value=True), \
                    mock.patch.object(owner, "fingerprint", return_value=self.VALID_FP), \
                    mock.patch("sys.stdout", buf):
                fp = owner.setup(dcfg)
            self.assertEqual(fp, self.VALID_FP)
            self.assertIn("root:root", buf.getvalue())
            self.assertIn("/etc/pcmcp/owner_key.pin", buf.getvalue())


class TestSelftestFolderMapGuard(unittest.TestCase):
    def test_sample_plan_raises_value_error_when_fmap_missing(self):
        inv = {"items": [], "inventory_hash": "abc", "scope_root_id": "root"}
        with self.assertRaises(ValueError):
            selftest.sample_plan(inv, None)
        with self.assertRaises(ValueError):
            selftest.sample_plan(inv, {})


if __name__ == "__main__":
    unittest.main()
