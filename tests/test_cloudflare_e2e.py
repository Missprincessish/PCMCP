"""End to end (BP-1.8 §6 step 5, §14 A3 + A5): build the wheel, install it into a temp venv (not the source folder), and send a
real report through a loopback proxy to `wrangler dev` (the real Worker code with a local D1). The proxy drops the reply to the
first POST, so the client's in-run retry sends the SAME event again; local D1 must hold exactly 1 row. The captured body is then
replayed twice more (3 sends in all): still 1 row. Needs node + `npm install` in analytics-worker/, so it is skipped without them."""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "analytics-worker"
WRANGLER = WORKER / "node_modules" / ".bin" / "wrangler"
TOKEN = "local-dev-token"
PORT = 8787
WIRE_KEYS = {"event", "uuid", "distinct_id", "day", "timestamp", "properties"}


def _port_open(port):
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


@unittest.skipUnless(WRANGLER.exists() and shutil.which("node"), "needs node and `npm install` in analytics-worker/")
class CloudflareEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if _port_open(PORT):
            raise unittest.SkipTest("port 8787 is busy")
        cls.tmp = Path(tempfile.mkdtemp())
        cls.persist = cls.tmp / "wrangler-state"
        env = dict(os.environ, WRANGLER_SEND_METRICS="false", WRANGLER_HIDE_BANNER="true")
        subprocess.run([str(WRANGLER), "d1", "migrations", "apply", "pcmcp-analytics", "--local", "--persist-to", str(cls.persist)],
                       cwd=WORKER, env=env, check=True, capture_output=True, timeout=120, input="y\n", text=True)
        cls.log = open(cls.tmp / "wrangler.log", "w")
        cls.dev = subprocess.Popen([str(WRANGLER), "dev", "--local", "--ip", "127.0.0.1", "--port", str(PORT),
                                    "--persist-to", str(cls.persist), "--var", "INGEST_TOKEN:" + TOKEN, "--var", "DASH_KEY:e2e-dash"],
                                   cwd=WORKER, env=env, stdout=cls.log, stderr=subprocess.STDOUT)
        end = time.time() + 90
        while not _port_open(PORT):
            if time.time() > end or cls.dev.poll() is not None:
                cls.tearDownClass()
                raise RuntimeError("wrangler dev did not start; see " + str(cls.tmp / "wrangler.log"))
            time.sleep(0.5)

    @classmethod
    def tearDownClass(cls):
        dev = getattr(cls, "dev", None)
        if dev and dev.poll() is None:
            dev.terminate()
            try:
                dev.wait(timeout=20)
            except subprocess.TimeoutExpired:
                dev.kill()
        if getattr(cls, "log", None):
            cls.log.close()

    def _rows(self):
        out = subprocess.run([str(WRANGLER), "d1", "execute", "pcmcp-analytics", "--local", "--persist-to", str(self.persist), "--json",
                              "--command", "SELECT uuid, kind, source FROM events"],
                             cwd=WORKER, capture_output=True, text=True, timeout=120,
                             env=dict(os.environ, WRANGLER_SEND_METRICS="false", WRANGLER_HIDE_BANNER="true"))
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)[0]["results"]

    def test_installed_wheel_lost_reply_retry_stores_one_row(self):
        seen = []

        class Proxy(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                hdrs = {k: v for k, v in self.headers.items() if k.lower() in ("authorization", "content-type", "user-agent")}
                seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
                req = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, self.path), data=body, method="POST", headers=hdrs)
                try:
                    with urllib.request.urlopen(req, timeout=10) as r:
                        code, data = r.status, r.read()
                except urllib.error.HTTPError as e:
                    code, data = e.code, e.read()
                if len(seen) == 1:              # the Worker stored it, but the client never hears back
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            wheels = self.tmp / "wheels"
            venv = self.tmp / "venv"
            subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True, timeout=120)
            py = venv / ("Scripts" if os.name == "nt" else "bin") / "python"
            subprocess.run([str(py), "-m", "pip", "wheel", "--no-deps", "-q", "-w", str(wheels), str(ROOT)], check=True, timeout=600,
                           capture_output=True)
            whl = next(wheels.glob("pcmcp-*.whl"))
            subprocess.run([str(py), "-m", "pip", "install", "-q", "--no-deps", str(whl)], check=True, timeout=300, capture_output=True)
            script = (
                "import json, sys\n"
                "from pathlib import Path\n"
                "from pcmcp_swarm.analytics import reporting as R\n"
                "assert not R.running_from_source()\n"
                "R.DESTINATION = {'host': sys.argv[1], 'token': sys.argv[2], 'name': 'e2e'}\n"
                "p = {'analytics': Path(sys.argv[3])}\n"
                "R.acknowledge(p, 'on'); R.record(p, 'mcp_tool', True, tool='swarm_status'); R.record(p, 'mcp_tool', False, tool='swarm_scan')\n"
                "v = R._resolve_version()\n"
                "prev = R.preview_event(p, v)['events']\n"
                "res = R.send_if_due(p, v)\n"
                "print(json.dumps({'result': res, 'preview': prev, 'version': v}))\n"
            )
            state = self.tmp / "state"
            state.mkdir()
            env = {k: v for k, v in os.environ.items() if k not in ("PYTEST_CURRENT_TEST", "PCMCP_NO_REAL_REPORTS", "PYTHONPATH")}
            out = subprocess.run([str(py), "-I", "-c", script, "http://127.0.0.1:%d" % srv.server_port, TOKEN, str(state)],
                                 capture_output=True, text=True, timeout=120, cwd=str(self.tmp), env=env)
            self.assertEqual(out.returncode, 0, out.stderr)
            got = json.loads(out.stdout.strip().splitlines()[-1])
            self.assertEqual(got["result"], "sent")
            self.assertEqual(len(seen), 2)                                  # lost reply + in-run retry
            b1, b2 = json.loads(seen[0][2]), json.loads(seen[1][2])
            self.assertEqual(b1, b2)                                        # same event, same uuid, on retry
            self.assertEqual(set(b1), {"batch"})
            ev = b1["batch"][0]
            self.assertEqual(set(ev), WIRE_KEYS)                            # A5: only §4.1 keys
            path, hdr = seen[1][0], seen[1][1]
            self.assertEqual(path, "/v1/events")
            self.assertEqual(hdr["authorization"], "Bearer " + TOKEN)
            self.assertFalse([h for h in hdr if h.startswith("posthog")])
            pv = [e for e in got["preview"] if e["event"] == ev["event"]][0]
            self.assertEqual({k: pv[k] for k in ("event", "day", "properties")},
                             {k: ev[k] for k in ("event", "day", "properties")})   # A5: preview == what is sent
            self.assertTrue(pv["distinct_id"].startswith("<random ID"))      # preview is read-only: the ID is made at send
            self.assertEqual(ev["properties"]["tool_counts"], {"swarm_status": 1, "swarm_scan": 1})
            self.assertEqual(ev["properties"]["error_counts"], {"swarm_scan": 1})
            rows = self._rows()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["uuid"], ev["uuid"])
            for _ in range(2):                                              # A3: 3 sends of the same event in all
                req = urllib.request.Request("http://127.0.0.1:%d/v1/events" % PORT, data=seen[0][2], method="POST",
                                             headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    self.assertEqual(json.loads(r.read()), {"results": {ev["uuid"]: {"result": "ok"}}})
            self.assertEqual(len(self._rows()), 1)
        finally:
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
