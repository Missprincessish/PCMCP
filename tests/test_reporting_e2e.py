"""SIMULATED receiver on loopback that follows the Worker's reply contract (BP-1.8 §5.1). Proves our request shape and result handling."""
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
        codes = {"401": (401, "bad_token"), "400": (400, "bad_field:x"), "413": (413, "too_big"), "429": (429, "rate_limited"), "503": (503, "db_unavailable")}
        if MODE[0] in codes:
            code, err = codes[MODE[0]]; b = json.dumps({"error": err}).encode()
            self.send_response(code); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b); return
        res = {e["uuid"].lower(): {"result": "ok"} for e in body["batch"]} if MODE[0] == "ok" else {}
        b = json.dumps({"results": res}).encode(); self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

class T(unittest.TestCase):
    def test_wire(self):
        srv = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
        R.DESTINATION = {"host": "http://127.0.0.1:%d" % srv.server_port, "token": "pcmcp_ingest_TESTONLY"}
        try:
            d = Path(tempfile.mkdtemp()); (d / "analytics").mkdir(); p = {"analytics": d / "analytics"}
            R.acknowledge(p, "on"); R.record(p, "mcp_tool", True, tool="swarm_status")
            for mode, want in (("503", "failed"), ("ok", "sent")):
                MODE[0] = mode
                self.assertEqual(R.send_if_due(p, "1.4.0", today="2026-11-29", now=10 if mode == "503" else 10000), want)
            path, hdr, body = SEEN[-1]
            self.assertEqual(path, "/v1/events"); self.assertEqual(hdr["authorization"], "Bearer pcmcp_ingest_TESTONLY")
            self.assertEqual(hdr["content-type"], "application/json"); self.assertEqual(hdr["user-agent"], "pcmcp-reporting")
            self.assertEqual([h for h in hdr if h.startswith("posthog")], [])          # only Authorization, Content-Type, User-Agent
            self.assertEqual(set(body), {"batch"}); self.assertEqual(len(body["batch"]), 1)   # no created_at (E3)
            ev = body["batch"][0]
            self.assertEqual(set(ev), {"event", "uuid", "distinct_id", "day", "timestamp", "properties"})
            self.assertEqual(ev["uuid"], SEEN[0][2]["batch"][0]["uuid"])               # same event ID on the retry
            self.assertEqual(ev["properties"]["tool_counts"], {"swarm_status": 1})
            for mode, want in (("401", "rejected"), ("400", "rejected"), ("413", "rejected"), ("none", "rejected"), ("429", "failed")):
                d2 = Path(tempfile.mkdtemp()); (d2 / "analytics").mkdir(); p2 = {"analytics": d2 / "analytics"}
                R.acknowledge(p2, "on"); R.record(p2, "mcp_tool", True); MODE[0] = mode
                self.assertEqual(R.send_if_due(p2, "1.4.0", today="2026-11-29", now=1), want, mode)   # 2xx without our result is NOT success
        finally:
            R.DESTINATION = _ORIGINAL; srv.shutdown()
