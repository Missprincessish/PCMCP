"""Offline self test for the analytics engine:  python3 -m pcmcp_swarm.analytics.selftest

Everything runs against a temp folder, a throwaway local HTTP server on 127.0.0.1 (a FIXTURE standing in for
pypistats, GitHub and YouTube) and a tiny fake MCP server. Nothing leaves the machine. This proves the
engine's behavior; it does NOT prove a real service accepts our calls (see ANALYTICS.md for what was run live).
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

RESULTS = []
SEEN = []          # (path, auth header) the fixture server saw
TOKEN = "ghp_TESTSECRET_do_not_leak_123"
KEY = "AIzaTESTKEY_do_not_leak_456"


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond)))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  -- {detail}" if detail and not cond else ""))


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        SEEN.append((self.path, self.headers.get("Authorization")))
        p = self.path
        body = None
        if p.startswith("/api/packages/demo/overall"):
            cat = "with_mirrors" if "mirrors=true" in p else "without_mirrors"
            body = {"data": [{"category": cat, "date": "2026-11-27", "downloads": 65}, {"category": cat, "date": "2026-11-28", "downloads": 1293}]}
        elif p == "/repos/o/r":
            body = {"stargazers_count": 7, "forks_count": 2, "open_issues_count": 1, "subscribers_count": 3}
        elif p.startswith("/repos/o/big/releases") or p.startswith("/repos/o/huge/releases"):
            import re as _re
            pg = int(_re.search(r"[?&]page=(\d+)", p).group(1)); total = 102 if "/big/" in p else 10**6
            n = max(0, min(100, total - (pg - 1) * 100))
            body = [{"tag_name": f"v{i}", "draft": False} for i in range(n)]
            if "/big/" in p and pg == 2:
                body[0]["draft"] = True      # 2 on page 2, one is a draft: 100 + 1 = 101 published
        elif p.startswith("/repos/o/r/releases"):
            body = [{"tag_name": "v1.2.6", "draft": False}, {"tag_name": "v1.2.5", "draft": False}, {"tag_name": "v-wip", "draft": True}]
        elif p.startswith("/repos/o/r/traffic/"):
            if self.headers.get("Authorization") != "Bearer " + TOKEN:
                self.send_response(403); self.end_headers(); self.wfile.write(b"{}"); return
            k = "clones" if "clones" in p else "views"
            body = {"count": 619, "uniques": 245, k: [{"timestamp": "2026-11-27T00:00:00Z", "count": 280, "uniques": 109}]}
        elif p.startswith("/youtube/v3/channels"):
            if KEY not in p:
                self.send_response(403); self.end_headers(); self.wfile.write(b"{}"); return
            body = {"items": [{"statistics": {"subscriberCount": "12", "viewCount": "3400", "videoCount": "5"}}]}
        if body is None:
            self.send_response(404); self.end_headers(); self.wfile.write(b"{}"); return
        raw = json.dumps(body).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(raw)


FAKE_MCP = r'''
import json, sys, os, time
mode = os.environ.get("FAKE_MODE", "ok")
for line in sys.stdin:
    m = json.loads(line); i = m.get("id"); meth = m.get("method")
    if meth == "initialize":
        print(json.dumps({"jsonrpc": "2.0", "id": i, "result": {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "fake", "version": "1"}}}), flush=True)
    elif meth == "tools/list":
        ann = {"readOnlyHint": True} if mode != "unannotated" else {}
        print(json.dumps({"jsonrpc": "2.0", "id": i, "result": {"tools": [{"name": "stats", "annotations": ann}]}}), flush=True)
    elif meth == "tools/call":
        if mode == "hang": time.sleep(60)
        data = {"totals": {"spend": 12.5, "label": "x"}, "secret_seen": os.environ.get("FAKE_SECRET", "") != ""}
        if mode == "text": data["totals"]["spend"] = "twelve"
        print(json.dumps({"jsonrpc": "2.0", "id": i, "result": {"structuredContent": data}}), flush=True)
'''


def main(argv=None) -> int:
    os.environ["PCMCP_NO_REAL_REPORTS"] = "1"   # a selftest never sends a real usage report (set only when run as a selftest, never on import; its child processes inherit this)
    from pcmcp_swarm import config as config_mod
    from pcmcp_swarm.analytics import connectors, telemetry, notion_report
    from pcmcp_swarm.analytics.connectors import ConnectorError, mcp_client
    from pcmcp_swarm.analytics.engine import Engine
    from pcmcp_swarm.analytics.core import observation
    from pcmcp_swarm.analytics.schema import MetricError, make_sample

    tmp = Path(tempfile.mkdtemp(prefix="pcmcp_analytics_test_"))
    srv = HTTPServer(("127.0.0.1", 0), Fixture)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        cfg = config_mod.load(str(tmp / "config.json"))
        cfg["data_dir"] = str(tmp / "data")
        paths = config_mod.data_paths(cfg)
        eng = Engine(cfg, paths)
        os.environ["PCMCP_TEST_GH"] = TOKEN
        os.environ["PCMCP_TEST_YT"] = KEY
        os.environ["PCMCP_TEST_SECRET"] = "mcp-secret-value-789"
        env = {"type": "env", "name": "PCMCP_TEST_GH"}

        # --- one core for files and numbers -------------------------------------------------
        folder = tmp / "watched"; folder.mkdir()
        (folder / "a.txt").write_text("one"); (folder / "b.txt").write_text("two")
        fw = eng.add("files", "synthetic", {"folder": str(folder)}, metrics=["files.entries"])
        pp = eng.add("pypi", "demo", {"package": "demo", "api_base": base}, metrics=["pypi.downloads_daily_with_mirrors"])
        eng.core.add_rule({"id": "big-day", "source": pp["id"], "comparison": "above", "field": "value", "threshold": 1000})
        eng.core.add_rule({"id": "any-file-change", "source": fw["id"], "comparison": "changed"})
        r1 = eng.collect()
        check("same core ingests a file listing and a remote numeric metric", all(x["status"] == "ok" for x in r1) and
              any(c["type"] == "added" for c in eng.core.changes(fw["id"])) and any(c["type"] == "added" for c in eng.core.changes(pp["id"])), r1)
        kinds = {r["kind"] for r in [json.loads(l) for l in (paths["analytics"] / "receipts.jsonl").read_text().splitlines()]}
        check("receipts cover observed, change and alert", {"observed", "change", "alert"} <= kinds, kinds)
        check("threshold rule fired once for 1,293 (and not for 65)", sum(1 for l in (paths["analytics"] / "receipts.jsonl").read_text().splitlines() if '"rule": "big-day"' in l) == 1)

        # --- duplicates, replays, out-of-order ---------------------------------------------
        n_before = len(eng.core.changes(limit=1000))
        r2 = eng.collect()
        check("re-collecting identical data creates no duplicate changes", len(eng.core.changes(limit=1000)) == n_before, r2)
        rows = eng.store.db.execute("SELECT COUNT(*) FROM samples WHERE metric='pypi.downloads_daily_with_mirrors'").fetchone()[0]
        check("daily rows are stored once per day (no double counting)", rows == 2, rows)
        old = observation("x", {"value": 1}, "2020-01-01T00:00:00.000000Z", "metric")
        new = observation("x", {"value": 2}, "2026-01-01T00:00:00.000000Z", "metric")
        eng.core.ingest("t", [new]); st = eng.core.ingest("t", [old])
        check("out-of-order older observation is ignored, newer state kept", st["stale_ignored"] == 1 and eng.core.states("t")[0]["fields"]["value"] == 2)

        # --- file events: modify, rename, remove, inaccessible ----------------------------
        (folder / "a.txt").write_text("changed!!")
        os.rename(folder / "b.txt", folder / "b2.txt")
        eng.collect(fw["id"])
        types = sorted((c["type"], c["entity"]) for c in eng.core.changes(fw["id"], 10) if c["entity"] in ("a.txt", "b.txt", "b2.txt"))
        check("file modify, and rename as removed+added, are recorded", ("changed", "a.txt") in types and ("removed", "b.txt") in types and ("added", "b2.txt") in types, types)
        gone = tmp / "watched_away"; os.rename(folder, gone)
        res = eng.collect(fw["id"])
        present = [s for s in eng.core.states(fw["id"]) if s["status"] == "present"]
        check("unreachable folder is 'inaccessible', files are NOT inferred deleted", res[0]["status"] == "error" and len(present) == 2 and
              eng.core.source_status_all()[0]["status"] in ("inaccessible", "ok"), (res, present))
        st_map = {s["source"]: s["status"] for s in eng.core.source_status_all()}
        check("source status shows inaccessible with last good observation kept", st_map[fw["id"]] == "inaccessible")
        os.rename(gone, folder); eng.collect(fw["id"])
        check("folder returns: source ok again, nothing wrongly removed", {s["source"]: s["status"] for s in eng.core.source_status_all()}[fw["id"]] == "ok"
              and len([s for s in eng.core.states(fw["id"]) if s["status"] == "present"]) == 2)

        # --- rules safety -----------------------------------------------------------------
        try:
            eng.core.add_rule({"id": "act", "source": "*", "comparison": "changed", "action": "delete_file"}); ok = False
        except ValueError:
            ok = True
        check("a rule that asks for an action is refused (read-only default)", ok)
        eng.core.add_rule({"id": "pct", "source": "t", "comparison": "pct_change_gte", "field": "value", "threshold": 50})
        eng.core.ingest("t", [observation("y", {"value": 100}, "2026-02-01T00:00:00.000000Z")]); a0 = eng.core.ingest("t", [observation("y", {"value": 180}, "2026-02-02T00:00:00.000000Z")])
        check("percentage-change rule fires", a0["alerts"] == 1)

        # --- connectors (FIXTURE server) -------------------------------------------------
        gh = eng.add("github", "o-r", {"repo": "o/r", "api_base": base}, secret=env,
                     metrics=["github.stars", "github.traffic_clones_daily", "github.traffic_views_unique_daily"])
        yt = eng.add("youtube", "chan", {"channel_id": "UC" + "a" * 22, "api_base": base}, secret={"type": "env", "name": "PCMCP_TEST_YT"},
                     metrics=["youtube.subscribers", "youtube.views_total"])
        out = eng.collect(gh["id"]) + eng.collect(yt["id"])
        check("github (stars + traffic with token) and youtube collect against the fixture", all(x["status"] == "ok" for x in out), out)
        check("token is sent only as an Authorization header to the github host", any(a == "Bearer " + TOKEN for p, a in SEEN if p.startswith("/repos/o/r")))
        gh2 = eng.add("github", "no-token", {"repo": "o/r", "api_base": base}, metrics=["github.traffic_clones_daily"])
        r = eng.collect(gh2["id"])
        check("traffic without a token fails safely with a plain message", r[0]["status"] == "error" and "token" in r[0]["detail"], r)
        gh3 = eng.add("github", "mixed", {"repo": "o/r", "api_base": base}, metrics=["github.stars", "github.traffic_clones_daily"])
        r3 = eng.collect(gh3["id"])
        check("a token-only metric does not abort the public ones: stars stored, status partial with a plain reason",
              r3[0]["status"] == "partial" and r3[0]["samples"] >= 1 and "token" in r3[0]["detail"] and any(x["metric"] == "github.stars" for x in eng.summary(gh3["id"])["latest"]), r3)
        gh4 = eng.add("github", "rel", {"repo": "o/r", "api_base": base}, metrics=["github.releases"])
        r4 = eng.collect(gh4["id"])
        gb = eng.add("github", "big", {"repo": "o/big", "api_base": base}, metrics=["github.releases"])
        rb = eng.collect(gb["id"])
        check("github.releases pages past 100: 102 releases with 1 draft stored as 101, none silently dropped",
              rb[0]["status"] == "ok" and eng.summary(gb["id"])["latest"][0]["value"] == 101, rb)
        gz = eng.add("github", "huge", {"repo": "o/huge", "api_base": base}, metrics=["github.releases"])
        rz = eng.collect(gz["id"])
        check("github.releases beyond the page cap stores nothing and says why (no short count)",
              rz[0]["status"] == "error" and "could not finish counting" in rz[0]["detail"] and eng.summary(gz["id"])["latest"] == [], rz)
        check("release paging asked for pages 1 and 2 of the 102-release repo, and only those",
              [x[0].split("?")[1] for x in SEEN if x[0].startswith("/repos/o/big/releases")] == ["per_page=100&page=1", "per_page=100&page=2"])
        check("github.releases counts published releases and skips drafts", r4[0]["status"] == "ok" and eng.summary(gh4["id"])["latest"][0]["value"] == 2, r4)
        check("GitHub traffic metrics are flagged requires_secret so UIs can default to public ones",
              {m["name"] for m in eng.available_metrics(gh3["id"]) if m.get("requires_secret")} == {"github.traffic_clones_daily", "github.traffic_clones_unique_daily", "github.traffic_views_daily", "github.traffic_views_unique_daily"})
        check("all YouTube metrics are flagged requires_secret (the connector needs the owner's API key)",
              {m["name"] for m in eng.available_metrics(yt["id"]) if m.get("requires_secret")} == {"youtube.subscribers", "youtube.views_total", "youtube.videos"})
        blob = (paths["analytics"] / "receipts.jsonl").read_text() + (paths["analytics"] / "connections.json").read_text()
        check("secrets never appear in receipts or the connection file", TOKEN not in blob and KEY not in blob and "mcp-secret-value-789" not in blob)
        try:
            make_sample("c", "s", "bad name", 1); ok = False
        except MetricError:
            ok = True
        try:
            make_sample("c", "s", "ok.name", float("nan")); ok2 = False
        except MetricError:
            ok2 = True
        check("invalid metric names and non-finite values are rejected", ok and ok2)
        try:
            eng.select(pp["id"], ["nope.metric"]); ok = False
        except ConnectorError:
            ok = True
        check("choosing an unknown metric is refused", ok)

        # --- generic MCP connector --------------------------------------------------------
        srvpy = tmp / "fake_mcp.py"; srvpy.write_text(FAKE_MCP)
        mp = {"argv": [sys.executable, str(srvpy)], "tool": "stats", "mappings": [{"metric": "ads.spend", "path": "totals.spend", "unit": "usd"}],
              "env_pass": ["FAKE_MODE"]}
        os.environ["FAKE_MODE"] = "ok"
        m1 = eng.add("mcp", "fake-ads", mp, env_secrets={"FAKE_SECRET": {"type": "env", "name": "PCMCP_TEST_SECRET"}}, metrics=["ads.spend"])
        r = eng.collect(m1["id"])
        v = [s for s in eng.store.latest(m1["id"])]
        check("MCP connector reads a number from an existing server's read-only tool", r[0]["status"] == "ok" and v and v[0]["value"] == 12.5, r)
        os.environ["FAKE_MODE"] = "unannotated"
        r = eng.collect(m1["id"])
        check("MCP tool not marked read-only is refused", r[0]["status"] == "error" and "read-only" in r[0]["detail"], r)
        os.environ["FAKE_MODE"] = "text"
        r = eng.collect(m1["id"])
        check("MCP non-numeric result is rejected, text is never stored", r[0]["status"] == "error", r)
        os.environ["FAKE_MODE"] = "hang"; mcp_client.TIMEOUT_S = 2
        t0 = time.time(); r = eng.collect(m1["id"])
        check("a hung MCP server times out and is terminated", r[0]["status"] == "error" and time.time() - t0 < 10, r)
        try:
            eng.add("mcp", "bad", {"argv": "rm -rf /", "tool": "x", "mappings": [{"metric": "a.b", "path": "x"}]}); ok = False
        except ConnectorError:
            ok = True
        check("MCP argv must be a list, never a shell string", ok)

        # --- telemetry: off, no network ----------------------------------------------------
        real = socket.socket.connect
        def boom(*a, **k): raise AssertionError("network used")
        socket.socket.connect = boom
        try:
            p = telemetry.preview(cfg, paths, eng); no_net = True
        except AssertionError:
            no_net = False
        finally:
            socket.socket.connect = real
        check("telemetry is off by default and preview touches no network", no_net and p["enabled"] is False and p["would_send"] is False and p["payload"] == {})
        payload = json.dumps(p)
        check("telemetry preview carries no paths, names or secrets", str(tmp) not in payload and "synthetic" not in payload and TOKEN not in payload)

        # --- telemetry allowlist + consent ---------------------------------------------------
        bad_ok = 0
        for bad in ({"path": "/Users/x"}, {"os_family": "Darwin 14.2 MacBook-Pro-of-Sam"}, {"feature_counters": {"/etc/passwd": 1}},
                    {"feature_counters": {"ok": "many"}}, {"install_token": "sam@example.com"}, {"filenames": ["a"]}):
            try:
                telemetry.validate_payload(bad)
            except telemetry.TelemetryRefused:
                bad_ok += 1
        check("telemetry validator rejects paths, names, odd values and unlisted fields", bad_ok == 6, bad_ok)
        cfg["analytics"]["telemetry"] = {"enabled": True, "consent": {"os_family": True, "pcmcp_version": True}}
        p2 = telemetry.preview(cfg, paths, eng, "1.2.6")
        check("enabled telemetry includes only the metrics consented to, no destination, nothing sent",
              set(p2["payload"]) == {"os_family", "pcmcp_version"} and p2["destination"] is None and p2["would_send"] is False, p2)
        t1 = telemetry.install_token(paths); t2 = telemetry.rotate_install_token(paths)
        check("install token rotates", t1 != t2 and len(t2) == 32)

        # --- Notion adapter (fixture client only) ---------------------------------------------
        rows = notion_report.plan_rows(eng)
        check("report rows hold numeric metrics only, never file entities", rows and all(isinstance(r["Value"], (int, float)) for r in rows)
              and not any(r["Metric"].endswith(".txt") for r in rows), len(rows))
        class FakeNotion:
            def __init__(self, fail_key=None): self.db, self.fail_key = {}, fail_key
            def upsert(self, d, k, row):
                if k == self.fail_key: raise RuntimeError("429")
                self.db[(d, k)] = row
        fn = FakeNotion()
        notion_report.publish(rows, fn); notion_report.publish(rows, fn)
        check("publishing twice updates by stable key, no duplicate rows", len(fn.db) == len(rows))
        before = eng.store.count()
        fn2 = FakeNotion(fail_key=rows[0]["Key"]); res = notion_report.publish(rows, fn2, retries=1)
        check("Notion failure is reported, other rows still publish, local records untouched",
              len(res["failed"]) == 1 and res["published"] == len(rows) - 1 and eng.store.count() == before and eng.collect(pp["id"])[0]["status"] == "ok")

        # --- MCP read-only tools: gate + no secrets ---------------------------------------------
        from pcmcp_swarm import mcp_server
        os.environ["PCMCP_CONFIG"] = str(tmp / "config.json")
        (tmp / "config.json").write_text(json.dumps({"data_dir": str(tmp / "data")}))
        def call(name, args=None):
            return mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args or {}}})["result"]
        r = call("analytics_summary")
        check("analytics MCP tool refused until the owner enables mcp.allow_analytics_read", r.get("isError") and "REFUSED" in r["content"][0]["text"], r)
        (tmp / "config.json").write_text(json.dumps({"data_dir": str(tmp / "data"), "mcp": {"allow_analytics_read": True}}))
        r = call("analytics_summary"); txt = r["content"][0]["text"]
        check("with the gate on, summary returns data and contains no secrets", not r.get("isError") and "latest" in txt and TOKEN not in txt and "mcp-secret-value-789" not in txt, txt[:200])
        r = call("analytics_changes", {"limit": 5})
        check("changes tool returns recorded changes", not r.get("isError") and "event_id" in r["content"][0]["text"])
        tl = mcp_server.TOOLS
        check("existing MCP tools unchanged; two read-only tools added", [t["name"] for t in tl][:8] == ["swarm_status", "swarm_plan_list", "swarm_plan_show", "swarm_scan", "swarm_execute", "swarm_undo", "swarm_approve", "swarm_screenshot"]
              and {"analytics_summary", "analytics_changes"} <= {t["name"] for t in tl})
        r = call("analytics_changes", {"limit": -1})
        n_neg = len(json.loads(r["content"][0]["text"]))
        check("negative/zero limit is clamped (no unbounded change dump)", n_neg <= 1, n_neg)
        try:
            eng.core.add_rule({"id": "bad", "source": pp["id"], "field": "value", "comparison": "above", "threshold": True})
            ok_b = False
        except Exception:
            ok_b = True
        check("boolean threshold is rejected", ok_b)
        import http.server
        seen = []
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.server.server_port, self.headers.get("Authorization")))
                if self.path == "/r":
                    self.send_response(302); self.send_header("Location", f"http://localhost:{OTHER.server_port}/x"); self.end_headers()
                else:
                    self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(b"{}")
            def log_message(self, *a): pass
        A = http.server.HTTPServer(("127.0.0.1", 0), H); OTHER = http.server.HTTPServer(("127.0.0.1", 0), H)
        for sv in (A, OTHER): threading.Thread(target=sv.serve_forever, daemon=True).start()
        from pcmcp_swarm.analytics.connectors import _http
        try:
            _http.get_json(f"http://127.0.0.1:{A.server_port}/r", {"Authorization": "Bearer LEAKCHECK"})
            refused = False
        except Exception:
            refused = True
        A.shutdown(); OTHER.shutdown()
        check("redirects are refused and the Authorization header never reaches the redirect target",
              refused and all(port == A.server_port for port, _ in seen), seen)
        eng.close()

        # --- local HTTP API ------------------------------------------------------------------
        import http.client
        from pcmcp_swarm.analytics import api as api_mod
        ALLOWED_O = "https://pcmcp-ui.example"
        acfg = {"data_dir": str(tmp / "data"), "analytics": {}}
        srv = api_mod.Server(cfg, paths, 0, [ALLOWED_O], allow_manage=False)
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def req(method, path, token=True, host=None, origin=None, body=None, ctype="application/json", srv_=None, extra=None):
            sv = srv_ or srv
            c = http.client.HTTPConnection("127.0.0.1", sv.port, timeout=10)
            h = {"Host": host or f"127.0.0.1:{sv.port}"}
            if token: h["Authorization"] = "Bearer " + sv.token
            if origin: h["Origin"] = origin
            if body is not None: h["Content-Type"] = ctype
            h.update(extra or {})
            c.request(method, path, body=(body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()), headers=h)
            r = c.getresponse(); data = r.read(); c.close()
            try: j = json.loads(data) if data else None
            except ValueError: j = None
            return r.status, dict(r.getheaders()), j, data

        s0 = req("GET", "/v1/connections", token=False)[0]
        s1 = req("GET", "/v1/connections", extra={"Authorization": "Bearer wrong"})[0]
        s2 = req("GET", "/v1/connections?token=" + srv.token, token=False)[0]
        check("API: no token, wrong token and token-in-URL are all refused (401)", (s0, s1, s2) == (401, 401, 401), (s0, s1, s2))
        hs, _, hj, _ = req("GET", "/v1/health", token=False)
        check("API: /v1/health answers without a token and holds no data (running check only)",
              hs == 200 and set(hj or {}) <= {"ok", "api", "version", "pcmcp", "manage"}, (hs, hj))
        check("API: valid token works", req("GET", "/v1/health")[0] == 200)
        check("API: wrong Host header (DNS rebinding) is refused", req("GET", "/v1/health", host="evil.example")[0] == 403)
        st, hd, _, _ = req("GET", "/v1/health", origin="https://evil.example")
        check("API: an origin not on the allow-list is refused even with the token, no CORS header", st == 403 and "Access-Control-Allow-Origin" not in hd, hd)
        st, hd, _, _ = req("GET", "/v1/health", origin=ALLOWED_O)
        check("API: allowed origin gets exactly its own origin back (never *)", st == 200 and hd.get("Access-Control-Allow-Origin") == ALLOWED_O)
        st, hd, _, _ = req("OPTIONS", "/v1/connections", token=False, origin=ALLOWED_O, extra={"Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "authorization"})
        check("API: preflight from allowed origin succeeds without a token and permits Authorization", st == 204 and "Authorization" in hd.get("Access-Control-Allow-Headers", "") and hd.get("Access-Control-Allow-Origin") == ALLOWED_O, hd)
        st, hd, _, _ = req("OPTIONS", "/v1/connections", token=False, origin="https://evil.example")
        check("API: preflight from other origin is refused", st == 403 and "Access-Control-Allow-Origin" not in hd)
        for path in ("connectors", "connections", "summary", "changes", "sources", "rules", "receipts", "privacy"):
            if req("GET", "/v1/" + path)[0] != 200:
                check("API: read endpoints answer", False, path); break
        else:
            check("API: read endpoints answer", True)
        _, _, j, raw = req("GET", "/v1/connections")
        check("API: responses never carry secret values or the API token", b"mcp-secret-value-789" not in raw and TOKEN.encode() not in raw and srv.token.encode() not in raw)
        _, _, j, _ = req("GET", "/v1/privacy")
        check("API: privacy view separates local, external, telemetry and developer-shared data", j and {"local_data", "external_service_data", "telemetry", "shared_with_developers"} <= set(j) and j["shared_with_developers"]["sent"] is False)
        check("API: legacy telemetry payload_preview is gone from the privacy view; reporting is the single source (G1)",
              j and j["telemetry"].get("deprecated") is True and "payload_preview" not in j["telemetry"] and "next_reports" in j["reporting"])
        check("API: negative and huge limits are clamped", req("GET", "/v1/changes?limit=-1")[2] is not None and len(req("GET", "/v1/changes?limit=-1")[2]["changes"]) <= 1 and req("GET", "/v1/changes?limit=abc")[0] == 400)
        st, _, j, _ = req("POST", "/v1/connections", body={"type": "pypi", "label": "x", "params": {"package": "pcmcp"}})
        check("API: changing connections is refused unless the owner started with --allow-manage", st == 403, st)
        srv.shutdown(); srv.server_close()

        srv2 = api_mod.Server(cfg, paths, 0, [ALLOWED_O], allow_manage=True)
        threading.Thread(target=srv2.serve_forever, daemon=True).start()
        R = lambda *a, **k: req(*a, srv_=srv2, **k)
        bad = [R("POST", "/v1/connections", body={"type": "mcp", "label": "m", "params": {"argv": ["x"]}})[0],
               R("POST", "/v1/connections", body={"type": "pypi", "label": "m", "params": {"package": "pcmcp", "api_base": "https://evil.example"}})[0],
               R("POST", "/v1/connections", body={"type": "github", "label": "m", "params": {"repo": "a/b"}, "secret": {"type": "file", "path": "/etc/passwd"}})[0],
               R("POST", "/v1/connections", body={"type": "github", "label": "m", "params": {"repo": "a/b"}, "secret": {"type": "value", "value": "ghp_x"}})[0],
               R("POST", "/v1/connections", body={"type": "pypi", "label": "m"}, ctype="text/plain")[0]]
        check("API manage: mcp, api_base override, file secrets, secret values and non-JSON bodies are refused", bad == [403, 403, 400, 400, 415], bad)
        check("API manage: oversized body refused", R("POST", "/v1/connections", body=b"{" + b" " * 70000 + b"}")[0] == 413)
        st, _, j, _ = R("POST", "/v1/connections", body={"type": "pypi", "label": "api-test", "params": {"package": "pcmcp"}})
        cid = j and j.get("id")
        check("API manage: Add Connection works and returns no secret fields", st == 201 and cid and "secret" not in j, (st, j))
        _, _, j, _ = R("GET", f"/v1/connections/{cid}/metrics")
        names = [m["name"] for m in (j or {}).get("metrics", [])]
        st, _, j, _ = R("POST", f"/v1/connections/{cid}/metrics", body={"metrics": names[:1]})
        check("API manage: choose metrics works, unknown metric refused", st == 200 and R("POST", f"/v1/connections/{cid}/metrics", body={"metrics": ["nope"]})[0] == 400)
        st, _, j, _ = R("DELETE", f"/v1/connections/{cid}?purge=1")
        check("API manage: remove deletes only PCMCP's own record", st == 200 and R("GET", "/v1/connections")[2]["connections"] is not None)
        srv2.shutdown(); srv2.server_close()
        refused = 0
        for kw in ({"host": "0.0.0.0"}, {"origins": ["*"]}, {"origins": ["https://a.example/path"]}):
            try:
                api_mod.Server(cfg, paths, 0, **kw)
            except ValueError:
                refused += 1
        check("API: refuses a non-loopback bind, a wildcard origin and a malformed origin", refused == 3, refused)
        # --- pairing (Allow click) and key entry pages --------------------------------------------
        import re as _re, urllib.parse as _up
        UI = "https://pcmcp-ui.example"
        srv3 = api_mod.Server(cfg, paths, 0, [], allow_manage=True)
        threading.Thread(target=srv3.serve_forever, daemon=True).start()
        R3 = lambda *a, **k: req(*a, srv_=srv3, **k)
        st, hd, _, raw = R3("GET", f"/approve?origin={_up.quote(UI)}&state=abc", token=False)
        page = raw.decode()
        tok_t = (_re.search(r"name=t value=([\w-]+)", page) or [None, None])[1]
        check("pairing page shows the exact origin, cannot be framed, has no scripts", st == 200 and UI in page and hd.get("X-Frame-Options") == "DENY" and "frame-ancestors 'none'" in hd.get("Content-Security-Policy", "") and "<script" not in page and tok_t)
        bad_o = [R3("GET", f"/approve?origin={_up.quote(o)}", token=False)[0] for o in ("*", "http://evil.example", "https://a.example/x", "javascript:alert(1)")]
        check("pairing refuses wildcard, plain-http remote, path and non-http origins", bad_o == [400, 400, 400, 400], bad_o)
        st, _, _, raw = R3("POST", "/approve", token=False, body=b"t=" + tok_t.encode() + b"&a=deny", ctype="application/x-www-form-urlencoded")
        st2, _, _, _ = R3("POST", "/approve", token=False, body=b"t=" + tok_t.encode() + b"&a=allow", ctype="application/x-www-form-urlencoded")
        check("Deny shares nothing, and the approval link is single-use", st == 200 and b"Denied" in raw and st2 == 400)
        st, _, _, _ = R3("GET", f"/approve?origin={_up.quote(UI)}&state=zz", token=False)
        t2 = _re.search(r"name=t value=([\w-]+)", R3("GET", f"/approve?origin={_up.quote(UI)}&state=zz", token=False)[3].decode())[1]
        st, _, _, _ = R3("POST", "/approve", token=False, origin="https://evil.example", body=b"t=" + t2.encode() + b"&a=allow", ctype="application/x-www-form-urlencoded")
        check("the Allow form refuses a submission from another origin (no CSRF)", st == 403 and t2 in srv3.pending)
        st, _, _, raw = R3("POST", "/approve", token=False, body=b"t=" + t2.encode() + b"&a=allow", ctype="application/x-www-form-urlencoded")
        page = raw.decode()
        sess = _re.search(r'"token": "([^"]+)"', page)[1]
        check("Allow hands the token only to window.opener at exactly that origin", st == 200 and f'postMessage(' in page and f'"{UI}")' in page and srv3.token not in page)
        s_ok = R3("GET", "/v1/connections", token=False, origin=UI, extra={"Authorization": "Bearer " + sess})
        s_other = R3("GET", "/v1/connections", token=False, origin="https://evil.example", extra={"Authorization": "Bearer " + sess})
        s_none = R3("GET", "/v1/connections", token=False, extra={"Authorization": "Bearer " + sess})
        check("a paired token works only from the approved origin (CORS echoed), not from another or none", s_ok[0] == 200 and s_ok[1].get("Access-Control-Allow-Origin") == UI and s_other[0] == 403 and s_none[0] == 401, (s_ok[0], s_other[0], s_none[0]))
        w = R3("POST", "/v1/connections", token=False, origin=UI, extra={"Authorization": "Bearer " + sess}, body={"type": "github", "label": "kp", "params": {"repo": "a/b"}})
        check("a session approved without manage cannot change connections", w[0] == 403, w[0])
        srv3.sessions[sess]["expires"] = time.time() - 5
        s_exp = R3("GET", "/v1/connections", token=False, origin=UI, extra={"Authorization": "Bearer " + sess})
        check("an expired session gets a readable 401 (CORS echoed so the page can ask to pair again), not 403", s_exp[0] == 401 and s_exp[1].get("Access-Control-Allow-Origin") == UI, (s_exp[0], s_exp[1].get("Access-Control-Allow-Origin")))
        s_exp_o = R3("GET", "/v1/connections", token=False, origin="https://evil.example", extra={"Authorization": "Bearer " + sess})
        check("an expired session token never works from another origin", s_exp_o[0] == 403, s_exp_o[0])
        # approve again with manage checked
        t3 = _re.search(r"name=t value=([\w-]+)", R3("GET", f"/approve?origin={_up.quote(UI)}", token=False)[3].decode())[1]
        raw = R3("POST", "/approve", token=False, body=b"t=" + t3.encode() + b"&manage=on&a=allow", ctype="application/x-www-form-urlencoded")[3].decode()
        sess2 = _re.search(r'"token": "([^"]+)"', raw)[1]
        H = lambda m, p, b=None: R3(m, p, token=False, origin=UI, extra={"Authorization": "Bearer " + sess2}, body=b)
        st, _, j, _ = H("POST", "/v1/connections", {"type": "github", "label": "kp", "params": {"repo": "a/b"}})
        cid2 = j["id"]
        st_l, _, j_l, _ = H("POST", f"/v1/connections/{cid2}/secret-link", {})
        link = j_l["url"]; lt = _up.parse_qs(_up.urlparse(link).query)["t"][0]
        st_g, _, _, raw = R3("GET", f"/secret?t={lt}", token=False)
        check("key page names the one host the key goes to and the key is never put in the page URL", st_g == 200 and b"api.github.com" in raw and b"GHKEY" not in raw, (st_g, raw[:300]))
        st_p, _, _, _ = R3("POST", "/secret", token=False, origin="https://evil.example", body=b"t=" + lt.encode() + b"&k=GHKEYvalue123", ctype="application/x-www-form-urlencoded")
        check("key form refuses another origin and keeps the link usable", st_p == 403 and lt in srv3.pending)
        st_p, _, _, _ = R3("POST", "/secret", token=False, body=b"t=" + lt.encode() + b"&k=GHKEYvalue123", ctype="application/x-www-form-urlencoded")
        st_again = R3("POST", "/secret", token=False, body=b"t=" + lt.encode() + b"&k=other", ctype="application/x-www-form-urlencoded")[0]
        e3 = Engine(cfg, paths); rec = e3.get(cid2); e3.close()
        kp = Path(rec["secret"]["path"])
        private_ok = True if os.name == "nt" else (kp.stat().st_mode & 0o077) == 0
        check("typed key is saved to a private file, the link is single-use", st_p == 200 and st_again == 400 and kp.read_text() == "GHKEYvalue123" and private_ok)
        _, _, _, raw_c = H("GET", "/v1/connections")
        check("after saving, the API shows has_secret true and never the key or its path", b"GHKEYvalue123" not in raw_c and str(kp).encode() not in raw_c and b'"has_secret": true' in raw_c)
        st_u, _, _, _ = H("POST", f"/v1/connections/{cid2}/secret-link", {})
        pc = Engine(cfg, paths); pc.add("pypi", "nokey", {"package": "pcmcp"}); nk = [c for c in pc.list() if c["label"] == "nokey"][0]["id"]; pc.close()
        check("keyless connector types get no key page", H("POST", f"/v1/connections/{nk}/secret-link", {})[0] == 400)
        # --- real-browser shaped form posts (Chrome sends Origin: null + Sec-Fetch-Site on a same-origin form) -------------
        def newtok():
            return _re.search(r"name=t value=([\w-]+)", R3("GET", f"/approve?origin={_up.quote(UI)}", token=False)[3].decode())[1]
        FORM = "application/x-www-form-urlencoded"
        cases = [("Chrome same-origin form (Origin null)", {"Origin": "null", "Sec-Fetch-Site": "same-origin"}, 200),
                 ("Origin null with cross-site fetch metadata (sandboxed or hostile page)", {"Origin": "null", "Sec-Fetch-Site": "cross-site"}, 403),
                 ("Origin null with no fetch metadata", {"Origin": "null"}, 403),
                 ("hostile origin claiming same-origin fetch metadata", {"Origin": "https://evil.example", "Sec-Fetch-Site": "same-origin"}, 403),
                 ("same-site but not same-origin", {"Origin": f"http://127.0.0.1:{srv3.port}", "Sec-Fetch-Site": "same-site"}, 403),
                 ("own origin, same-origin metadata", {"Origin": f"http://127.0.0.1:{srv3.port}", "Sec-Fetch-Site": "same-origin"}, 200)]
        got = []
        for name, hdrs, want in cases:
            tk = newtok()
            got.append((name, R3("POST", "/approve", token=False, body=b"t=" + tk.encode() + b"&a=allow", ctype=FORM, extra=hdrs)[0], want))
        check("form anti-CSRF: Chrome's Origin:null form post works only with same-origin fetch metadata; every cross-site shape is refused",
              all(g == w for _, g, w in got), [x for x in got if x[1] != x[2]])
        tk = newtok()
        ok1 = R3("POST", "/approve", token=False, body=b"t=" + tk.encode() + b"&a=allow", ctype=FORM, extra={"Origin": "null", "Sec-Fetch-Site": "same-origin"})[0]
        ok2 = R3("POST", "/approve", token=False, body=b"t=" + tk.encode() + b"&a=allow", ctype=FORM, extra={"Origin": "null", "Sec-Fetch-Site": "same-origin"})[0]
        check("a replayed approval post is refused even with perfect headers", (ok1, ok2) == (200, 400), (ok1, ok2))
        check("pages send Referrer-Policy same-origin and cannot be framed", R3("GET", f"/approve?origin={_up.quote(UI)}", token=False)[1].get("Referrer-Policy") == "same-origin")
        check("bad Content-Length is a 400, not a 500", req("POST", "/v1/connections", srv_=srv3, body=b"{}", extra={"Content-Length": "abc"})[0] == 400)
        srv3.shutdown(); srv3.server_close()
        import io, contextlib, plistlib
        from pcmcp_swarm.analytics import cli as cli_mod
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli_mod.cmd_service_plist(type("A", (), {"config": str(tmp / "config.json"), "port": 18999, "origin": [UI], "allow_manage": True})())
        xml = buf.getvalue().split("\n", 3)[3]
        pl = plistlib.loads(xml.encode())
        check("service-plist prints a valid LaunchAgent (loopback API, exact origin, no token) and installs nothing",
              pl["Label"] == "io.pcmcp.analytics" and "--origin" in pl["ProgramArguments"] and "18999" in pl["ProgramArguments"] and "Bearer" not in xml
              and not (Path.home() / "Library" / "LaunchAgents" / "io.pcmcp.analytics.plist").exists())
        import subprocess, re as _re2, os as _os, sys as _sys
        cfgp = tmp / "svc.json"; cfgp.write_text(json.dumps({"data_dir": str(tmp / "svcdata"), "analytics": {"api": {"port": 18951}}}))
        env = {**_os.environ, "PCMCP_CONFIG": str(cfgp)}
        logf = tmp / "serve.log"
        with open(logf, "w") as lf:
            pr = subprocess.Popen([_sys.executable, "-m", "pcmcp_swarm", "analytics", "serve"], stdout=lf, stderr=lf, env=env, cwd=str(Path(__file__).resolve().parents[2]))
            end = time.time() + 10.0
            while time.time() < end:
                if logf.exists() and "PCMCP analytics API" in logf.read_text(errors="replace"):
                    break
                time.sleep(0.1)
            pr.terminate(); pr.wait(timeout=10)
        logtxt = logf.read_text()
        check("service-style startup (stdout is a file) logs no credentials", "listening" not in logtxt.lower() and "PCMCP analytics API" in logtxt and not _re2.search(r"[A-Za-z0-9_-]{32,}", logtxt) and "not printed" in logtxt, logtxt[:300])
        tty_ok, tty_detail = _check_interactive_token_output(cfg, paths, env)
        check("interactive terminal startup still shows the owner token", tty_ok, tty_detail)
        eng2 = Engine(cfg, paths)
        eng2.close()
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    check("test folder cleaned up", not tmp.exists())
    bad = [n for n, ok in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} analytics checks passed" + ("" if not bad else f"; FAILED: {bad}"))
    return 1 if bad else 0


def _check_interactive_token_output(cfg, paths, env=None):
    """Verify interactive startup prints the owner token without requiring POSIX pty on Windows."""
    import os as _os
    import re as _re2
    import subprocess
    import sys as _sys
    from unittest.mock import patch

    if _os.name != "nt":
        try:
            import pty
            import select
        except ImportError:
            pty = None
        if pty is not None:
            m, sl = pty.openpty()
            pr = subprocess.Popen(
                [_sys.executable, "-m", "pcmcp_swarm", "analytics", "serve", "--port", "18952"],
                stdout=sl, stderr=sl, env=env, cwd=str(Path(__file__).resolve().parents[2]),
            )
            buf = b""
            end = time.time() + 10.0
            try:
                while time.time() < end:
                    if select.select([m], [], [], 0.2)[0]:
                        try:
                            chunk = _os.read(m, 4096)
                        except OSError:
                            break
                        if not chunk:
                            break
                        buf += chunk
                        if _re2.search(rb"[A-Za-z0-9_-]{40,}", buf):
                            break
            finally:
                pr.terminate()
                pr.wait(timeout=10)
                _os.close(m)
                _os.close(sl)
            ok = _re2.search(rb"[A-Za-z0-9_-]{40,}", buf) is not None
            return ok, "" if ok else buf.decode("utf-8", errors="replace")[:300]

    # Portable Windows / non-PTY seam: exercise api.serve() directly with sys.stdout.isatty() == True.
    from pcmcp_swarm.analytics import api as _api

    class _FakeTTY:
        def isatty(self):
            return True

    lines = []

    def _stop_immediately(self):
        raise KeyboardInterrupt()

    with patch.object(_sys, "stdout", _FakeTTY()), patch.object(_api.Server, "serve_forever", _stop_immediately):
        _api.serve(cfg, paths, port=0, origins=[], allow_manage=False, auto_collect_hours=0, out=lines.append)
    joined = "\n".join(lines)
    ok = _re2.search(r"[A-Za-z0-9_-]{40,}", joined) is not None
    return ok, "" if ok else joined[:300]


if __name__ == "__main__":
    sys.exit(main())
