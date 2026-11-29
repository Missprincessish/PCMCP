"""Optional real-browser check of the local API's CORS/auth behaviour (needs Chrome/Chromium on PATH).

Runs headless Chrome against two throwaway pages on different localhost origins: one allow-listed, one not.
Everything is local and temporary. Limits: this proves normal cross-origin fetch + preflight + bearer-token behaviour.
It does NOT test Chrome's Local Network Access prompt, which only applies to pages served from a public https origin
(for example a published website); that must be tested from the real published page.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from .. import config as config_mod
from . import api as api_mod

PAGE = """<!doctype html><meta charset=utf-8><body>pending<script>
const API = %(api)s, TOKEN = %(token)s, WRONG = "wrong";
async function t(path, tok) {
  try { const r = await fetch(API + path, {headers: {Authorization: "Bearer " + tok}});
        const j = await r.json(); return {status: r.status, body: j}; }
  catch (e) { return {error: String(e.name)}; }
}
(async () => {
  const out = {good: await t("/v1/health", TOKEN), wrong: await t("/v1/health", WRONG), conns: await t("/v1/connections", TOKEN)};
  document.body.textContent = "RESULT:" + JSON.stringify(out);
})();
</script>"""


def _chrome():
    for n in ("google-chrome", "chromium", "chromium-browser"):
        p = shutil.which(n)
        if p:
            return p
    return None


def _serve_page(html):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            b = html.encode(); self.send_response(200); self.send_header("Content-Type", "text/html"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
        def log_message(self, *a): pass
    s = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


def run() -> list:
    chrome = _chrome()
    if not chrome:
        return [("browser check skipped: no Chrome/Chromium found", None, "")]
    tmp = Path(tempfile.mkdtemp(prefix="pcmcp_browser_check_"))
    results, servers = [], []
    try:
        (tmp / "config.json").write_text(json.dumps({"data_dir": str(tmp / "data")}))
        cfg = config_mod.load(str(tmp / "config.json")); paths = config_mod.data_paths(cfg)
        # reserve two page origins first so the API can allow-list one of them
        ok_page = _serve_page(""); bad_page = _serve_page("")
        ok_origin = f"http://127.0.0.1:{ok_page.server_address[1]}"
        srv = api_mod.Server(cfg, paths, 0, [ok_origin])
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        api = f"http://127.0.0.1:{srv.port}"
        for s in (ok_page, bad_page):
            s.shutdown(); s.server_close()
        pages = {}
        for name, port in (("allowed", ok_page.server_address[1]), ("other", bad_page.server_address[1])):
            html = PAGE % {"api": json.dumps(api), "token": json.dumps(srv.token)}
            s = HTTPServer(("127.0.0.1", port), type("H", (BaseHTTPRequestHandler,), {
                "do_GET": lambda self, h=html: (self.send_response(200), self.send_header("Content-Type", "text/html"), self.send_header("Content-Length", str(len(h.encode()))), self.end_headers(), self.wfile.write(h.encode())),
                "log_message": lambda self, *a: None}))
            threading.Thread(target=s.serve_forever, daemon=True).start(); servers.append(s)
            pages[name] = f"http://127.0.0.1:{port}/"
        def dom(url):
            r = subprocess.run([chrome, "--headless=new", "--no-sandbox", "--disable-gpu", f"--user-data-dir={tmp}/prof-{abs(hash(url))}",
                                "--virtual-time-budget=8000", "--dump-dom", url], capture_output=True, text=True, timeout=60)
            m = re.search(r"RESULT:(\{.*\})", r.stdout)
            return json.loads(m.group(1)) if m else None
        a, o = dom(pages["allowed"]), dom(pages["other"])
        results.append(("allow-listed page: fetch with token succeeds through a real preflight", bool(a and a["good"].get("status") == 200 and a["good"]["body"].get("ok")), json.dumps(a)[:200]))
        results.append(("allow-listed page: wrong token is a readable 401", bool(a and a["wrong"].get("status") == 401), ""))
        results.append(("allow-listed page: connections list readable", bool(a and a["conns"].get("status") == 200), ""))
        results.append(("other-origin page: browser blocks every response, even with the right token", bool(o and all("error" in v for v in o.values())), json.dumps(o)[:200]))
        srv.shutdown(); srv.server_close()
    finally:
        for s in servers:
            s.shutdown(); s.server_close()
        shutil.rmtree(tmp, ignore_errors=True)
    results.append(("browser check temp dir cleaned up", not tmp.exists(), ""))
    return results


if __name__ == "__main__":
    bad = 0
    for name, ok, detail in run():
        print(("[PASS] " if ok else "[SKIP] " if ok is None else "[FAIL] ") + name + ("" if ok else f"  -- {detail}"))
        bad += ok is False
    raise SystemExit(1 if bad else 0)
