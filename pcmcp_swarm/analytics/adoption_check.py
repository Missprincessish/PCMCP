"""Adoption report + telemetry-off proof:  python3 -m pcmcp_swarm.analytics.adoption_check

1. The adoption report is built from stored samples collected through the real engine from a local FIXTURE
   (a stand-in for pypistats/GitHub, NOT the real services) and checked for the spec's counting rules.
2. With defaults (telemetry never enabled), the CLI commands run in a subprocess whose sockets are guarded:
   any connection to a non-loopback address or any DNS lookup is recorded. The guard is proven by a positive
   control that tries a real hostname. Everything cleans up after itself.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import HTTPServer
from pathlib import Path

from .selftest import Fixture

R = []
HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]


def check(name, cond, detail=""):
    R.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  -- {detail}" if detail and not cond else ""))


GUARD = r'''
import socket, sys, runpy, json, os
LOG = []
_orig_connect, _orig_gai = socket.socket.connect, socket.getaddrinfo
def _loop(addr):
    return isinstance(addr, tuple) and str(addr[0]) in ("127.0.0.1", "::1", "localhost")
def connect(self, addr):
    if self.family != getattr(socket, "AF_UNIX", -1) and not _loop(addr):
        LOG.append(["connect", str(addr[0]) if isinstance(addr, tuple) else str(addr)]); raise OSError("guard: outbound blocked")
    return _orig_connect(self, addr)
def gai(host, *a, **k):
    if str(host) not in ("127.0.0.1", "::1", "localhost", None, ""):
        LOG.append(["dns", str(host)]); raise OSError("guard: dns blocked")
    return _orig_gai(host, *a, **k)
socket.socket.connect, socket.getaddrinfo = connect, gai
rc = 0
try:
    sys.argv = ["pcmcp"] + sys.argv[2:]
    runpy.run_module("pcmcp_swarm", run_name="__main__")
except SystemExit as e:
    rc = e.code or 0
open(sys.argv[0] + ".log" if False else os.environ["GUARD_LOG"], "w").write(json.dumps(LOG))
sys.exit(rc)
'''


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="pcmcp_adopt_"))
    srv = HTTPServer(("127.0.0.1", 0), Fixture)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    cfg = tmp / "config.json"
    cfg.write_text(json.dumps({"data_dir": str(tmp / "data")}))
    guard = tmp / "guard.py"
    guard.write_text(GUARD)
    env = {**os.environ, "PCMCP_CONFIG": str(cfg), "PYTHONPATH": str(REPO), "GUARD_LOG": str(tmp / "g.json")}

    def cli(*a, guarded=False):
        argv = [sys.executable, str(guard), "x", *a] if guarded else [sys.executable, "-m", "pcmcp_swarm", *a]
        r = subprocess.run(argv, env=env, capture_output=True, text=True, cwd=str(REPO), timeout=60)
        log = []
        if guarded and (tmp / "g.json").exists():
            log = json.loads((tmp / "g.json").read_text()); (tmp / "g.json").unlink()
        return r, log
    try:
        # ---- 1. report ----
        cli("analytics", "add", "pypi", "pcmcp", "--params", json.dumps({"package": "demo", "api_base": base}),
            "--metric", "pypi.downloads_daily_with_mirrors", "--metric", "pypi.downloads_daily_without_mirrors")
        cli("analytics", "add", "github", "repo", "--params", json.dumps({"repo": "o/r", "api_base": base}),
            "--metric", "github.stars", "--metric", "github.forks", "--metric", "github.releases")
        r, _ = cli("analytics", "adoption")
        check("adoption on an empty store says so plainly", "Nothing stored yet" in r.stdout, r.stdout + r.stderr)
        cr, _ = cli("analytics", "collect", "--json")
        check("collect through the shared engine stored both sources", cr.returncode == 0 and cr.stdout.count('"status": "ok"') == 2, cr.stdout + cr.stderr)
        r, _ = cli("analytics", "adoption", "--json")
        rep = json.loads(r.stdout)
        pw = rep["pypi"][0]["series"]
        check("PyPI headline is WITH mirrors and is the sum of stored days", rep["pypi"][0]["headline"] == "with_mirrors" and pw["with_mirrors"]["stored_total"] == 65 + 1293, json.dumps(pw))
        check("without-mirrors figure is shown beside it, not instead", "without_mirrors" in pw and pw["without_mirrors"]["days_stored"] == 2)
        gh = rep["github"][0]["public"]
        check("GitHub stars, forks and releases (drafts excluded) come through", gh["stars"]["value"] == 7 and gh["forks"]["value"] == 2 and gh["releases"]["value"] == 2, json.dumps(gh))
        check("no traffic section without a stored token (clones/views are not guessed)", rep["github"][0]["traffic_not_downloads"] == {})
        t, _ = cli("analytics", "adoption")
        check("text report carries the counting caveats", all(x in t.stdout for x in ("WITH mirrors", "not downloads", "Telemetry is off")), t.stdout)
        check("downloads, clones and views are never summed into one number", "total_adoption" not in json.dumps(rep))
        # ---- 2. telemetry off, network guard ----
        ctl, log = cli("analytics", "collect", guarded=True)   # positive control: connections to the fixture are loopback, so this must NOT log
        check("guard lets loopback through (fixture read works under it)", ctl.returncode == 0 and log == [], f"{ctl.stderr} {log}")
        cli("analytics", "add", "pypi", "real", "--params", json.dumps({"package": "pcmcp"}), "--metric", "pypi.downloads_daily_with_mirrors")
        pc, plog = cli("analytics", "collect", "pypi-real", guarded=True)
        check("positive control: a collect aimed at a real host IS caught by the guard", any(x[0] in ("dns", "connect") for x in plog), f"{plog} {pc.stderr}")
        cli("analytics", "remove", "pypi-real")
        all_log = []
        for cmd in (["telemetry", "preview"], ["telemetry", "preview", "--json"], ["list"], ["show"], ["adoption"], ["report"], ["sources"], ["changes"], ["receipts"], ["connectors"], ["metrics", "pypi-pcmcp"], ["rule", "list"]):
            r, lg = cli("analytics", *cmd, guarded=True)
            all_log += lg
            check(f"defaults, `analytics {' '.join(cmd)}`: no outbound traffic and exits cleanly", r.returncode == 0 and lg == [], f"{r.stderr[-200:]} {lg}")
        pv, _ = cli("analytics", "telemetry", "preview", "--json")
        pj = json.loads(pv.stdout)
        check("telemetry preview: disabled, every consent false, no destination, nothing would be sent",
              pj["enabled"] is False and all(v is False for v in pj["consent"].values()) and pj["destination"] is None and pj["would_send"] is False and pj["payload"] == {}, pv.stdout[:300])
        # static: which analytics modules can open network connections at all
        net = re.compile(r"urllib\.request|http\.client|import requests|socket\.create_connection|smtplib|ftplib")
        users = sorted(p.name for p in HERE.rglob("*.py") if net.search(p.read_text()) and not p.name.endswith("_check.py") and p.name not in ("selftest.py", "adoption_check.py", "click_check.py", "frontend_check.py", "browser_check.py"))
        check("only the connector HTTP helper can open outbound connections", users == ["_http.py"], str(users))
        tele = (HERE / "telemetry.py").read_text()
        check("telemetry module has no network code at all", not net.search(tele) and "socket" not in tele)
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    check("temp folder cleaned up", not tmp.exists())
    print(f"\n{sum(R)}/{len(R)} adoption + telemetry-off checks passed")
    return 0 if all(R) else 1


if __name__ == "__main__":
    sys.exit(main())
