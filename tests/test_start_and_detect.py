"""1.5.0: the dashboard can tell 'running' from 'not running', works at both 127.0.0.1 and localhost, shows a start command
that works from any Terminal, handles a busy port, and the one-click update installs into this Python."""
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from pcmcp_swarm import config as config_mod
from pcmcp_swarm.analytics import api, update


def _paths(tmp):
    cfg = config_mod.defaults(tmp)
    p = config_mod.data_paths(cfg)
    p["analytics"].mkdir(parents=True, exist_ok=True)
    return cfg, p


def _req(port, method, path, host=None, headers=None, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = {"Host": host or f"127.0.0.1:{port}"}
    h.update(headers or {})
    c.request(method, path, body=body, headers=h)
    r = c.getresponse(); d = r.read(); c.close()
    return r.status, d


class StartAndDetect(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg, self.paths = _paths(self.tmp)
        self.srv = api.Server(self.cfg, self.paths, 0, (), True)
        self.port = self.srv.port
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()

    def test_health_is_public_and_dataless(self):
        st, d = _req(self.port, "GET", "/v1/health")
        j = json.loads(d)
        self.assertEqual(st, 200)
        self.assertEqual(j["api"], "pcmcp.analytics")
        self.assertLessEqual(set(j), {"ok", "api", "version", "pcmcp", "manage"})

    def test_session_works_same_origin_on_localhost_and_127(self):
        tok = self.srv.mint_session(f"http://127.0.0.1:{self.port}", True)
        for host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}"):
            st, _ = _req(self.port, "GET", "/v1/connections", host=host,
                         headers={"Authorization": "Bearer " + tok, "Sec-Fetch-Site": "same-origin"})
            self.assertEqual(st, 200, host)
        # a POST from the localhost page carries Origin: http://localhost:<port>
        st, _ = _req(self.port, "POST", "/v1/rules", host=f"localhost:{self.port}",
                     headers={"Authorization": "Bearer " + tok, "Origin": f"http://localhost:{self.port}", "Content-Type": "application/json"},
                     body=json.dumps({"id": "r1", "source": "*", "comparison": "changed"}))
        self.assertEqual(st, 201)

    def test_foreign_origin_still_refused(self):
        tok = self.srv.mint_session(f"http://127.0.0.1:{self.port}", True)
        st, _ = _req(self.port, "GET", "/v1/connections", headers={"Authorization": "Bearer " + tok, "Origin": "https://evil.example"})
        self.assertEqual(st, 403)

    def test_index_carries_working_start_command(self):
        st, d = _req(self.port, "GET", "/")
        self.assertEqual(st, 200); self.assertIn(b"pcmcp-start", d)
        self.assertIn(sys.executable.encode(), d)
        self.assertIn(b"-m pcmcp_swarm analytics serve", d)

    def test_port_busy_by_pcmcp_is_named(self):
        h = api.port_holder(self.port)
        self.assertEqual(h["version"], api._version())          # it answers as PCMCP...
        self.assertFalse(h["pcmcp"])                             # ...but this test process's command line isn't pcmcp, so --replace must not stop it
        msg = api.busy_message(self.port, {**h, "pcmcp": True})
        self.assertIn("already used by PCMCP", msg)
        self.assertIn("--replace", msg)

    def test_port_busy_by_other_program_is_left_alone(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(1)
        port = s.getsockname()[1]
        try:
            h = api.port_holder(port)
            self.assertFalse(h["pcmcp"])
            self.assertIn("not PCMCP", api.busy_message(port, h))
            self.assertFalse(api.stop_old_pcmcp(port, out=lambda m: None, wait=0.5))
        finally:
            s.close()


class ReplaceOldPcmcp(unittest.TestCase):
    def test_replace_stops_old_pcmcp_process(self):
        tmp = Path(tempfile.mkdtemp())
        env = dict(os.environ, PCMCP_CONFIG=str(tmp / "config.json"))
        (tmp / "config.json").write_text(json.dumps({"data_dir": str(tmp / "data")}))
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        cmd = [sys.executable, "-m", "pcmcp_swarm", "analytics", "serve", "--port", str(port), "--auto-collect", "0"]
        root = str(Path(__file__).resolve().parents[1])
        old = subprocess.Popen(cmd, cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(60):
                if api.port_holder(port):
                    break
                time.sleep(0.1)
            busy = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(busy.returncode, 3)
            self.assertIn("already used by PCMCP", busy.stdout)
            new = subprocess.Popen(cmd + ["--replace"], cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            try:
                old.wait(timeout=15)
                for _ in range(60):
                    h = api.port_holder(port)
                    if h and h["pid"] == new.pid:
                        break
                    time.sleep(0.1)
                self.assertEqual(api.port_holder(port)["pid"], new.pid)
            finally:
                new.terminate(); new.wait(timeout=10)
        finally:
            if old.poll() is None:
                old.kill()


class OneClickUpdate(unittest.TestCase):
    def setUp(self):
        update._cache.clear()
        self.orig = update._fetch
        update._fetch = lambda url, timeout=8: {"info": {"version": "9.9.9"}}

    def tearDown(self):
        update._fetch = self.orig; update._cache.clear()

    def test_installs_exact_latest_into_this_python(self):
        seen = {}
        def run(cmd):
            seen["cmd"] = cmd
            return subprocess.CompletedProcess(cmd, 0, "Successfully installed pcmcp-9.9.9", "")
        r = update.apply("1.5.0", run=run)
        self.assertTrue(r["installed"]); self.assertEqual(r["to"], "9.9.9")
        self.assertEqual(seen["cmd"][0], sys.executable)
        self.assertIn("pcmcp==9.9.9", seen["cmd"])

    def test_failure_shows_pips_reason(self):
        r = update.apply("1.5.0", run=lambda c: subprocess.CompletedProcess(c, 1, "", "error: externally-managed-environment"))
        self.assertFalse(r["installed"]); self.assertIn("pipx", r["error"]); self.assertIn("externally-managed", r["detail"])

    def test_up_to_date_does_nothing(self):
        r = update.apply("9.9.9", run=lambda c: self.fail("must not run pip"))
        self.assertTrue(r["up_to_date"])

    def test_uvx_cache_refuses_in_place_install_with_refresh_hint(self):
        for exe, pref in (
            ("/home/user/.cache/uv/archive-v0/abc123/bin/python3", "/home/user/.cache/uv/archive-v0/abc123"),
            ("/usr/bin/python3", r"C:\Users\me\AppData\Local\uv\cache\archive-v0\deadbeef"),
        ):
            r = update.apply(
                "1.5.0",
                run=lambda c: self.fail("must not mutate ephemeral uvx cache"),
                executable=exe,
                prefix=pref,
                has_pip=False,
                uv_path="/usr/local/bin/uv",
            )
            self.assertFalse(r["installed"])
            self.assertIn("uvx --refresh pcmcp==9.9.9", r["error"])

    def test_uv_fallback_when_pip_absent(self):
        seen = {}
        def run(cmd):
            seen["cmd"] = cmd
            return subprocess.CompletedProcess(cmd, 0, "Installed 1 package in 12ms", "")
        r = update.apply(
            "1.5.0",
            run=run,
            executable="/opt/venv/bin/python3",
            prefix="/opt/venv",
            has_pip=False,
            uv_path="/usr/local/bin/uv",
        )
        self.assertTrue(r["installed"])
        self.assertEqual(r["to"], "9.9.9")
        self.assertEqual(
            seen["cmd"],
            ["/usr/local/bin/uv", "pip", "install", "--python", "/opt/venv/bin/python3", "--upgrade", "pcmcp==9.9.9"],
        )

    def test_missing_pip_and_uv_returns_actionable_guidance(self):
        r = update.apply(
            "1.5.0",
            run=lambda c: self.fail("must not run installer when pip and uv are missing"),
            executable="/opt/venv/bin/python3",
            prefix="/opt/venv",
            has_pip=False,
            uv_path=None,
        )
        self.assertFalse(r["installed"])
        self.assertIn("uv", r["error"])
        self.assertIn("ensurepip", r["error"])

    def test_no_module_named_pip_stderr_returns_guidance_and_detail(self):
        stderr = "/opt/venv/bin/python3: No module named pip"
        r = update.apply(
            "1.5.0",
            run=lambda c: subprocess.CompletedProcess(c, 1, "", stderr),
            executable="/opt/venv/bin/python3",
            prefix="/opt/venv",
            has_pip=True,
        )
        self.assertFalse(r["installed"])
        self.assertIn("uv tool upgrade pcmcp", r["error"])
        self.assertIn("pipx upgrade pcmcp", r["error"])
        self.assertIn("ensurepip", r["error"])
        self.assertIn("No module named pip", r["detail"])



class WeeklyReportSave(unittest.TestCase):
    def test_server_renders_escaped_report_and_never_overwrites(self):
        tmp = Path(tempfile.mkdtemp())
        cfg = config_mod.defaults(tmp); cfg.setdefault("analytics", {})["reports_dir"] = str(tmp / "reports")
        paths = config_mod.data_paths(cfg); paths["analytics"].mkdir(parents=True, exist_ok=True)
        srv = api.Server(cfg, paths, 0, (), True)
        rep = {"title": "PCMCP Report", "range": "7 days", "generated": "now", "sections": [
            {"title": "Files", "sources": [{"label": "<script>alert(1)</script>", "type": "files", "status": "ok", "last": "", "rows": [{"metric": "Files", "value": "<img src=x onerror=1>", "read": "t"}]}]},
            {"title": "Goals", "empty": "No goals"}]}
        a = api.route(srv, "POST", "/v1/reports/save", {}, {"report": rep}, {"manage": True})[1]["saved"]
        b = api.route(srv, "POST", "/v1/reports/save", {}, {"report": rep}, {"manage": True})[1]["saved"]
        self.assertNotEqual(a, b)
        html = Path(a).read_text()
        self.assertNotIn("<script", html); self.assertNotIn("<img", html); self.assertIn("&lt;script&gt;", html)
        with self.assertRaises(api.ApiError):
            api.route(srv, "POST", "/v1/reports/save", {}, {"html": "<!doctype html><script>x</script>"}, {"manage": True})
        srv.server_close()


if __name__ == "__main__":
    unittest.main()
