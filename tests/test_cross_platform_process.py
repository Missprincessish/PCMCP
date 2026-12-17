"""Cross-platform process discovery, strict argv matching, main-thread restart, and app.remove() platform guard tests."""
import json
import os
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from pcmcp_swarm import app as app_mod
from pcmcp_swarm import config as config_mod
from pcmcp_swarm.analytics import api


class StrictArgvMatching(unittest.TestCase):
    def test_accepts_pcmcp_serve_invocations(self):
        valid = [
            ["python", "-m", "pcmcp_swarm", "analytics", "serve"],
            ["/usr/bin/python3.12", "-u", "-m", "pcmcp_swarm", "analytics", "serve", "--port", "8765"],
            ["/context/PCMCP/venv/bin/python3", "-m", "pcmcp_swarm", "--config", "cfg.json", "analytics", "serve"],
            ["C:\\Python312\\python.exe", "-mpcmcp_swarm", "--config=cfg.json", "analytics", "serve", "--allow-manage"],
            ["pcmcp", "analytics", "serve"],
            ["/usr/local/bin/pcmcp-swarm", "--config", "/tmp/c.json", "analytics", "serve"],
            ["C:\\venv\\Scripts\\pcmcp.exe", "analytics", "serve"],
            ["/venv/bin/python3", "/venv/bin/pcmcp", "analytics", "serve", "--port", "8765"],
        ]
        for argv in valid:
            with self.subTest(argv=argv):
                self.assertTrue(api.is_pcmcp_serve_argv(argv))

    def test_rejects_unrelated_processes_in_pcmcp_directory(self):
        invalid = [
            [],
            ["/context/PCMCP/venv/bin/python3", "/context/PCMCP/tests/test_start_and_detect.py"],
            ["python3", "/context/PCMCP/server.py"],
            ["/context/PCMCP/venv/bin/python3", "-c", "import socket; s = socket.socket()"],
            ["/context/PCMCP/bin/other", "analytics", "serve"],
            ["python3", "-m", "other_pkg", "analytics", "serve"],
            ["python3", "-m", "pcmcp_swarm", "mcp"],
            ["python3", "-m", "pcmcp_swarm", "status"],
            ["pcmcp", "analytics", "list"],
            ["/context/PCMCP/node", "server.js"],
        ]
        for argv in invalid:
            with self.subTest(argv=argv):
                self.assertFalse(api.is_pcmcp_serve_argv(argv))


class OsNativePortDiscovery(unittest.TestCase):
    def test_linux_proc_fixture_maps_socket_inode_to_pid_and_cmdline(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            port = 8765
            ip_hex = f"{struct.unpack('=I', socket.inet_aton('127.0.0.1'))[0]:08X}"
            port_hex = f"{port:04X}"
            (proc / "net").mkdir()
            (proc / "net" / "tcp").write_text(
                "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
                f"   0: {ip_hex}:{port_hex} 00000000:0000 01 00000000:00000000 00:00000000 00000000  1000        0 11111 1 0 0\n"
                f"   1: {ip_hex}:{port_hex} 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 98765 1 0 0\n",
                encoding="utf-8",
            )
            pid_dir = proc / "4321"
            (pid_dir / "fd").mkdir(parents=True)
            os.symlink("socket:[98765]", pid_dir / "fd" / "3")
            (pid_dir / "cmdline").write_bytes(b"/usr/bin/python3\x00-m\x00pcmcp_swarm\x00analytics\x00serve\x00--port\x008765\x00")

            ok, pid, argv, cmd = api._linux_proc_port_owner(port, proc_root=proc)
            self.assertTrue(ok)
            self.assertEqual(pid, 4321)
            self.assertEqual(argv, ["/usr/bin/python3", "-m", "pcmcp_swarm", "analytics", "serve", "--port", "8765"])
            self.assertIn("pcmcp_swarm", cmd)
            self.assertTrue(api.is_pcmcp_serve_argv(argv))

    def test_linux_falls_back_to_lsof_or_ss_when_proc_unavailable(self):
        missing_proc = Path("/nonexistent-proc-dir-for-test")
        with mock.patch.object(sys, "platform", "linux"), \
             mock.patch.object(api, "_lsof_port_owner", return_value=(None, [], "")), \
             mock.patch.object(api, "_ss_port_owner", return_value=(2222, ["pcmcp", "analytics", "serve"], "pcmcp analytics serve")) as ss_mock:
            pid, argv, cmd = api._port_pid_and_argv(8765, proc_root=missing_proc)
            self.assertEqual(pid, 2222)
            self.assertTrue(api.is_pcmcp_serve_argv(argv))
            ss_mock.assert_called_once_with(8765)

    def test_macos_lsof_and_ps_discovery(self):
        def fake_run(cmd, **kw):
            if cmd[0] == "lsof":
                return subprocess.CompletedProcess(cmd, 0, "5555\n", "")
            if cmd[0] == "ps":
                return subprocess.CompletedProcess(cmd, 0, "/usr/bin/python3 -m pcmcp_swarm analytics serve --port 8765\n", "")
            raise AssertionError(f"unexpected command: {cmd}")

        with mock.patch.object(sys, "platform", "darwin"), \
             mock.patch.object(subprocess, "run", side_effect=fake_run):
            pid, argv, cmd = api._port_pid_and_argv(8765)
            self.assertEqual(pid, 5555)
            self.assertTrue(api.is_pcmcp_serve_argv(argv))

    def test_windows_netstat_and_cim_and_wmic_fallback(self):
        netstat_out = (
            "\r\nActive Connections\r\n\r\n"
            "  Proto  Local Address          Foreign Address        State           PID\r\n"
            "  TCP    127.0.0.1:8765         0.0.0.0:0              LISTENING       7777\r\n"
            "  TCP    127.0.0.1:9999         0.0.0.0:0              ESTABLISHED     8888\r\n"
        )
        self.assertEqual(api._windows_parse_netstat(netstat_out, 8765), 7777)
        self.assertIsNone(api._windows_parse_netstat(netstat_out, 9999))

        def fake_run_cim(cmd, **kw):
            if cmd[0] == "netstat":
                return subprocess.CompletedProcess(cmd, 0, netstat_out, "")
            if cmd[0] == "powershell":
                return subprocess.CompletedProcess(
                    cmd, 0, '"C:\\Program Files\\Python312\\python.exe" -m pcmcp_swarm analytics serve --port 8765\r\n', ""
                )
            raise AssertionError(f"unexpected command: {cmd}")

        with mock.patch.object(sys, "platform", "win32"), \
             mock.patch.object(subprocess, "run", side_effect=fake_run_cim):
            pid, argv, _ = api._port_pid_and_argv(8765)
            self.assertEqual(pid, 7777)
            self.assertTrue(api.is_pcmcp_serve_argv(argv))

        def fake_run_wmic(cmd, **kw):
            if cmd[0] == "netstat":
                return subprocess.CompletedProcess(cmd, 0, netstat_out, "")
            if cmd[0] == "powershell":
                raise FileNotFoundError("powershell")
            if cmd[0] == "wmic":
                return subprocess.CompletedProcess(
                    cmd, 0, "\r\nCommandLine=C:\\venv\\Scripts\\pcmcp.exe analytics serve\r\n", ""
                )
            raise AssertionError(f"unexpected command: {cmd}")

        with mock.patch.object(sys, "platform", "win32"), \
             mock.patch.object(subprocess, "run", side_effect=fake_run_wmic):
            pid, argv, _ = api._port_pid_and_argv(8765)
            self.assertEqual(pid, 7777)
            self.assertTrue(api.is_pcmcp_serve_argv(argv))


class RuntimePidFile(unittest.TestCase):
    def test_write_and_remove_pid_file_and_secondary_signal(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = config_mod.defaults(Path(tmp))
            paths = config_mod.data_paths(cfg)
            pid_file = api.write_serve_pid(paths, 8765)
            self.assertTrue(pid_file.is_file())
            self.assertEqual(pid_file.name, "serve-8765.pid.json")
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(pid_file.stat().st_mode), 0o600)
            rec = json.loads(pid_file.read_text(encoding="utf-8"))
            self.assertEqual(rec["pid"], os.getpid())
            self.assertEqual(rec["port"], 8765)

            # Simulate container restriction where socket-to-PID returns None but /v1/health answers as PCMCP.
            class _FakeResp:
                def __enter__(self): return self
                def __exit__(self, *a): return False
                def read(self): return json.dumps({"api": "pcmcp.analytics", "pcmcp": "1.5.0"}).encode()

            with mock.patch.object(api, "_port_pid_and_argv", return_value=(None, [], "")), \
                 mock.patch("urllib.request.urlopen", return_value=_FakeResp()), \
                 mock.patch.object(api, "_pid_argv", return_value=(["python3", "-m", "pcmcp_swarm", "analytics", "serve"], "python3 -m pcmcp_swarm analytics serve")):
                h = api.port_holder(8765, paths=paths)
                self.assertEqual(h["pid"], os.getpid())
                self.assertTrue(h["pcmcp"])
                self.assertEqual(h["version"], "1.5.0")

            # Verify non-PCMCP command line in PID file is still rejected.
            with mock.patch.object(api, "_port_pid_and_argv", return_value=(None, [], "")), \
                 mock.patch("urllib.request.urlopen", return_value=_FakeResp()), \
                 mock.patch.object(api, "_pid_argv", return_value=(["python3", "/context/PCMCP/other.py"], "python3 /context/PCMCP/other.py")):
                h = api.port_holder(8765, paths=paths)
                self.assertFalse(h["pcmcp"])

            api.remove_serve_pid(pid_file)
            self.assertFalse(pid_file.exists())


class MainThreadRestart(unittest.TestCase):
    def test_restart_soon_shuts_down_server_without_execve_in_thread(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = config_mod.defaults(Path(tmp))
            paths = config_mod.data_paths(cfg)
            paths["analytics"].mkdir(parents=True, exist_ok=True)
            srv = api.Server(cfg, paths, 0, (), True)
            done = threading.Event()

            def run_loop():
                srv.serve_forever(poll_interval=0.05)
                done.set()

            t = threading.Thread(target=run_loop, daemon=True)
            t.start()
            with mock.patch.object(os, "execve", side_effect=AssertionError("execve must not run in daemon thread")):
                srv.restart_soon(delay=0.05)
                self.assertTrue(done.wait(timeout=3.0), "serve_forever() did not exit cleanly")
                self.assertTrue(srv.restart_requested)
            srv.server_close()

    def test_resolve_relative_config_and_build_restart_spec_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            argv1 = ["--config", "rel/my.json", "analytics", "serve", "--port", "8765"]
            res1 = api.resolve_restart_argv(argv1, base)
            self.assertEqual(res1, ["--config", str(base / "rel" / "my.json"), "analytics", "serve", "--port", "8765"])

            argv2 = ["--config=rel/my.json", "analytics", "serve"]
            res2 = api.resolve_restart_argv(argv2, base)
            self.assertEqual(res2, [f"--config={base / 'rel' / 'my.json'}", "analytics", "serve"])

            # Installed site-packages mode: PYTHONSAFEPATH=1 set, run_cwd is site-packages root.
            installed_file = base / "venv" / "lib" / "python3.12" / "site-packages" / "pcmcp_swarm" / "analytics" / "api.py"
            cmd_i, env_i, cwd_i = api.build_restart_spec(
                argv1, base, app_token="tok123", env={"PCMCP_CONFIG": "rel/env.json"}, package_file=installed_file
            )
            self.assertEqual(env_i.get("PYTHONSAFEPATH"), "1")
            self.assertEqual(env_i.get("PCMCP_APP_SESSION"), "tok123")
            self.assertEqual(env_i.get("PCMCP_CONFIG"), str(base / "rel" / "env.json"))
            self.assertEqual(Path(cwd_i), installed_file.parents[2])
            self.assertEqual(cmd_i[1:3], ["-m", "pcmcp_swarm"])
            self.assertIn(str(base / "rel" / "my.json"), cmd_i)

            # Source-checkout mode: PYTHONSAFEPATH not set, source root prepended to PYTHONPATH.
            repo_root = Path(__file__).resolve().parents[1]
            src_file = repo_root / "pcmcp_swarm" / "analytics" / "api.py"
            cmd_s, env_s, cwd_s = api.build_restart_spec(
                argv1, base, app_token=None, env={"PATH": os.environ.get("PATH", "")}, package_file=src_file
            )
            self.assertNotIn("PYTHONSAFEPATH", env_s)
            self.assertEqual(env_s["PYTHONPATH"].split(os.pathsep)[0], str(repo_root))
            self.assertEqual(Path(cwd_s), base)

            # Verify `-m pcmcp_swarm` actually imports under the source-checkout restart env from an unrelated cwd.
            probe = subprocess.run(
                [sys.executable, "-c", "import pcmcp_swarm; print(pcmcp_swarm.__name__)"],
                cwd=cwd_s, env=env_s, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(probe.returncode, 0, probe.stderr)
            self.assertEqual(probe.stdout.strip(), "pcmcp_swarm")

    def test_windows_restart_spawns_process_instead_of_execve(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = config_mod.defaults(Path(tmp))
            paths = config_mod.data_paths(cfg)
            paths["analytics"].mkdir(parents=True, exist_ok=True)
            srv = api.Server(cfg, paths, 0, (), True)
            srv.restart_argv = ["analytics", "serve", "--port", "8765"]
            srv.server_close()

            with mock.patch.object(sys, "platform", "win32"), \
                 mock.patch.object(os, "execve", side_effect=AssertionError("execve must not be called on Windows")), \
                 mock.patch.object(subprocess, "Popen") as popen_mock:
                with self.assertRaises(SystemExit) as cm:
                    api._perform_restart(srv)
                self.assertEqual(cm.exception.code, 0)
                popen_mock.assert_called_once()
                args, kwargs = popen_mock.call_args
                self.assertEqual(args[0][1:3], ["-m", "pcmcp_swarm"])
                self.assertIn("env", kwargs)
                self.assertIn("cwd", kwargs)


class AppRemovePlatformGuard(unittest.TestCase):
    def test_remove_exits_cleanly_without_osascript_on_linux_and_windows(self):
        for plat in ("linux", "win32"):
            with self.subTest(platform=plat), tempfile.TemporaryDirectory() as tmp:
                fake_app = Path(tmp) / "PCMCP.app"
                fake_app.mkdir()
                messages = []
                with mock.patch.object(sys, "platform", plat), \
                     mock.patch.object(subprocess, "run", side_effect=AssertionError("osascript must not run")) as run_mock:
                    app_mod.remove(dest=tmp, out=messages.append)
                    app_mod._quit_app()
                    app_mod._trash(fake_app)
                run_mock.assert_not_called()
                self.assertTrue(fake_app.exists())
                self.assertTrue(any("macOS" in m for m in messages), messages)


if __name__ == "__main__":
    unittest.main()
