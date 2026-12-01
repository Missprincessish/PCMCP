"""Real-Chrome click regression for pairing: a person-equivalent click on Add Connection, then on Allow. Needs Chrome and Node.
Local throwaway data only. Does NOT cover a public https page or Chrome's local-network permission prompt."""
from __future__ import annotations

import json, shutil, subprocess, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from .. import config as config_mod
from . import api as api_mod

PAGE = """<!doctype html><meta charset=utf-8><button id=go>Add Connection</button><script type=module>
import { PcmcpClient } from "/pcmcp-client.js";
const c = new PcmcpClient({ api: %(api)s });
document.getElementById("go").addEventListener("click", async () => {
  try { await c.pair(); const r = await c._fetch(c.api + "/v1/connections", {headers: {Authorization: "Bearer " + c.token}});
        window.__result = {ok: c.paired, read: r.status}; }
  catch (e) { window.__result = {ok: false, error: String(e.message || e)}; }
});</script>"""


def run():
    chrome = next((shutil.which(n) for n in ("google-chrome", "chromium", "chromium-browser") if shutil.which(n)), None)
    node = shutil.which("node")
    if not chrome or not node:
        return [("click check skipped: needs Chrome and Node", None, "")]
    tmp = Path(tempfile.mkdtemp(prefix="pcmcp_click_check_"))
    servers = []
    try:
        (tmp / "config.json").write_text(json.dumps({"data_dir": str(tmp / "data")}))
        cfg = config_mod.load(str(tmp / "config.json")); paths = config_mod.data_paths(cfg)
        js = (Path(__file__).parent / "frontend" / "pcmcp-client.js").read_bytes()
        holder = {}
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/pcmcp-client.js":
                    b, ct = js, "text/javascript"
                else:
                    b, ct = (PAGE % {"api": json.dumps(holder["api"])}).encode(), "text/html"
                self.send_response(200); self.send_header("Content-Type", ct); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
            def log_message(self, *a): pass
        app = HTTPServer(("127.0.0.1", 0), H); servers.append(app)
        origin = f"http://127.0.0.1:{app.server_address[1]}"
        srv = api_mod.Server(cfg, paths, 0, [], allow_manage=True); servers.append(srv)
        holder["api"] = f"http://127.0.0.1:{srv.port}"
        for s in (app, srv):
            threading.Thread(target=s.serve_forever, daemon=True).start()
        out = []
        for mode, url, port in (("fixture", origin + "/", "9338"), ("rpg3", holder["api"] + "/", "9339")):
            p = subprocess.run([node, str(Path(__file__).parent / "click_check.mjs"), chrome, url, str(tmp / ("prof-" + mode)), port, mode], capture_output=True, text=True, timeout=90)
            rows = [("[" + mode + "] " + l[7:].split("  -- ")[0], l.startswith("[PASS]"), l.split("  -- ")[1] if "  -- " in l else "") for l in p.stdout.splitlines() if l.startswith("[")]
            out += rows or [("[" + mode + "] click check produced no result", False, p.stderr[-300:])]
        return out
    finally:
        for s in servers:
            s.shutdown(); s.server_close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    bad = 0
    for name, ok, d in run():
        print(("[PASS] " if ok else "[SKIP] " if ok is None else "[FAIL] ") + name + ("" if ok else f"  -- {d}"))
        bad += ok is False
    raise SystemExit(1 if bad else 0)
