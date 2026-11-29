"""Runs the JS client (frontend/pcmcp-client.js) against a live local server under Node. Needs `node`. Throwaway data only."""
from __future__ import annotations

import json, re, shutil, subprocess, tempfile, threading, urllib.parse, urllib.request
from pathlib import Path

from .. import config as config_mod
from . import api as api_mod


def run():
    node = shutil.which("node")
    if not node:
        return [("frontend client check skipped: node not found", None, "")]
    tmp = Path(tempfile.mkdtemp(prefix="pcmcp_frontend_check_"))
    try:
        (tmp / "config.json").write_text(json.dumps({"data_dir": str(tmp / "data")}))
        cfg = config_mod.load(str(tmp / "config.json")); paths = config_mod.data_paths(cfg)
        ui = "https://pcmcp-ui.example"
        srv = api_mod.Server(cfg, paths, 0, [], allow_manage=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.port}"
        page = urllib.request.urlopen(f"{base}/approve?origin={urllib.parse.quote(ui)}&state=s").read().decode()
        t = re.search(r"name=t value=([\w-]+)", page)[1]
        r = urllib.request.urlopen(urllib.request.Request(f"{base}/approve", data=f"t={t}&manage=on&a=allow".encode(), headers={"Content-Type": "application/x-www-form-urlencoded"}))
        sess = re.search(r'"token": "([^"]+)"', r.read().decode())[1]
        p = subprocess.run([node, str(Path(__file__).parent / "frontend" / "node_test.mjs"), base, sess, ui], capture_output=True, text=True, timeout=60)
        srv.shutdown(); srv.server_close()
        out = [(l[7:], l.startswith("[PASS]"), "") for l in p.stdout.splitlines() if l.startswith("[")]
        if not out:
            out = [("node client test produced no results", False, p.stderr[-300:])]
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    bad = 0
    for name, ok, d in run():
        print(("[PASS] " if ok else "[SKIP] " if ok is None else "[FAIL] ") + name + ("" if ok else f"  -- {d}"))
        bad += ok is False
    raise SystemExit(1 if bad else 0)
