"""SIMULATED receiver on loopback that follows the documented capture-v1 contract. Not PostHog; proves our request shape and result handling."""
import json, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from pcmcp_swarm.analytics import reporting as R
_ORIGINAL = R.DESTINATION

SEEN = []; MODE = ["ok"]

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        n = int(self.headers["Content-Length"]); body = json.loads(self.rfile.read(n))
        SEEN.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        if MODE[0] == "401": self.send_response(401); self.end_headers(); return
        if MODE[0] == "503": self.send_response(503); self.end_headers(); return
        res = {e["uuid"]: {"result": "ok"} for e in body["batch"]} if MODE[0] == "ok" else {}
        if MODE[0] == "drop": res = {e["uuid"]: {"result": "drop", "details": "invalid_options"} for e in body["batch"]}
        b = json.dumps({"results": res}).encode(); self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

class T(unittest.TestCase):
    def test_wire(self):
        srv = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
        R.DESTINATION = {"host": f"http://127.0.0.1:{srv.server_port:d}", "token": "phc_TESTONLY"}
        try:
            d = Path(tempfile.mkdtemp()); (d / "analytics").mkdir(); p = {"analytics": d / "analytics"}
            R.acknowledge(p, "on"); R.record(p, "mcp_tool", True)
            for mode, want in (("503", "failed"), ("ok", "sent")):
                MODE[0] = mode
                self.assertEqual(R.send_if_due(p, "1.4.0", today="2026-11-29", now=10 if mode == "503" else 10000), want)
            path, hdr, body = SEEN[-1]
            self.assertEqual(path, "/i/v1/analytics/events"); self.assertEqual(hdr["authorization"], "Bearer phc_TESTONLY")
            self.assertEqual(hdr["posthog-attempt"], "2"); self.assertEqual(hdr["posthog-request-id"], SEEN[0][1]["posthog-request-id"])
            self.assertEqual(body["batch"][0]["uuid"], SEEN[0][2]["batch"][0]["uuid"]); self.assertEqual(body["batch"][0]["options"], {"process_person_profile": False})
            for mode, want in (("401", "rejected"), ("none", "rejected"), ("drop", "rejected")):
                d2 = Path(tempfile.mkdtemp()); (d2 / "analytics").mkdir(); p2 = {"analytics": d2 / "analytics"}
                R.acknowledge(p2, "on"); R.record(p2, "mcp_tool", True); MODE[0] = mode
                self.assertEqual(R.send_if_due(p2, "1.4.0", today="2026-11-29", now=1), want, mode)   # 2xx without our result is NOT success
        finally:
            R.DESTINATION = _ORIGINAL; srv.shutdown()
