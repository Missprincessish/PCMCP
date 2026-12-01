"""Watch controls (owner's spec item 6: start, pause, edit, remove), rule authoring (item 3),
the real notification producer, and the readable reporting history."""
import os, tempfile, unittest
from pathlib import Path
from pcmcp_swarm import config as config_mod
from pcmcp_swarm.analytics import api, reporting
from pcmcp_swarm.analytics.connectors import make_sample
from pcmcp_swarm.analytics.engine import Engine


class Srv:
    def __init__(self, cfg, paths, manage=True):
        self.cfg, self.paths, self.allow_manage = cfg, paths, manage
    def engine(self): return Engine(self.cfg, self.paths)


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); (self.tmp / "data").mkdir()
        self.cfg = {"data_dir": str(self.tmp / "data"), "analytics": {"retention_days": 90}}
        self.paths = config_mod.data_paths(self.cfg); self.paths["analytics"].mkdir(parents=True, exist_ok=True)
        for k in ("DO_NOT_TRACK", "PCMCP_TELEMETRY"): os.environ.pop(k, None)
        self.srv = Srv(self.cfg, self.paths)
        eng = Engine(self.cfg, self.paths)
        self.cid = eng.add("pypi", "p", {"package": "x"}, None, None, ["pypi.downloads_daily_with_mirrors"])["id"]
        eng.close()

    def get(self, p, **kw): return api.route(self.srv, "GET", p, kw, None, {"manage": True})
    def post(self, p, body, auth=None): return api.route(self.srv, "POST", p, {}, body, auth if auth is not None else {"manage": True})
    def delete(self, p, auth=None): return api.route(self.srv, "DELETE", p, {}, None, auth if auth is not None else {"manage": True})

    def test_pause_resume_remove(self):
        st, c = self.post(f"/v1/connections/{self.cid}/enabled", {"enabled": False})
        self.assertEqual(st, 200); self.assertFalse(c["enabled"])
        st, c = self.get("/v1/connections")
        self.assertFalse(c["connections"][0]["enabled"])
        st, r = self.post(f"/v1/connections/{self.cid}/collect", None)
        self.assertEqual(r["results"][0]["status"], "skipped")          # a paused watch is never read
        st, c = self.post(f"/v1/connections/{self.cid}/enabled", {"enabled": True})
        self.assertTrue(c["enabled"])
        with self.assertRaises(api.ApiError) as e: self.post(f"/v1/connections/{self.cid}/enabled", {"enabled": "yes"})
        self.assertEqual(e.exception.status, 400)
        with self.assertRaises(api.ApiError) as e: self.post(f"/v1/connections/{self.cid}/enabled", {"enabled": False}, auth={"manage": False})
        self.assertEqual(e.exception.status, 403)
        st, r = self.delete(f"/v1/connections/{self.cid}")
        self.assertEqual(r["removed"], self.cid)

    def test_rule_authoring_and_notification_producer(self):
        st, n = self.get("/v1/notifications")
        self.assertEqual(n["notifications"], [])                        # honest empty state: nothing has fired
        with self.assertRaises(api.ApiError) as e: self.post("/v1/rules", {"id": "r1", "source": "*", "comparison": "above"})
        self.assertEqual(e.exception.status, 400)                       # threshold rule without field/threshold refused
        with self.assertRaises(api.ApiError) as e: self.post("/v1/rules", {"id": "r1", "source": "*", "comparison": "nuke"})
        self.assertEqual(e.exception.status, 400)
        for bad in ({"action": "notify"}, {"action": "delete_files"}, {"destination": "x"}):
            with self.assertRaises(api.ApiError) as e: self.post("/v1/rules", {"id": "r9", "source": "*", "comparison": "above", "field": "value", "threshold": 5, **bad})
            self.assertEqual(e.exception.status, 400)                   # an action is refused, never silently dropped
        st, r = self.get("/v1/rules"); self.assertEqual(r["rules"], [])  # and nothing was stored
        st, _ = self.post("/v1/rules", {"id": "r8", "source": "*", "comparison": "changed", "action": "none"}); self.assertEqual(st, 201)
        self.delete("/v1/rules/r8")
        st, rule = self.post("/v1/rules", {"id": "r1", "source": "*", "comparison": "above", "field": "value", "threshold": 5})
        self.assertEqual(st, 201); self.assertEqual(rule["action"], "none")     # rules can never run actions
        st, r = self.get("/v1/rules"); self.assertEqual([x["id"] for x in r["rules"]], ["r1"])
        # a real reading above the threshold makes the engine fire the rule, and the firing becomes a notification
        eng = Engine(self.cfg, self.paths)
        eng.store.add([make_sample(self.cid, "pypi", "pypi.downloads_daily_with_mirrors", 3, "downloads", "gauge", {"package": "x", "day": "2026-11-28"}, ts="2026-11-28T00:00:00.000000Z")])
        eng.core.ingest(self.cid, [])
        eng.store.add([make_sample(self.cid, "pypi", "pypi.downloads_daily_with_mirrors", 9, "downloads", "gauge", {"package": "x", "day": "2026-11-29"}, ts="2026-11-29T00:00:00.000000Z")])
        eng.close()
        eng = Engine(self.cfg, self.paths)
        from pcmcp_swarm.analytics.core import observation
        eng.core.ingest(self.cid, [observation("pypi.downloads_daily_with_mirrors[day=2026-11-29,package=x]", {"value": 9}, "2026-11-29T00:00:00.000000Z", "metric")])
        eng.close()
        st, n = self.get("/v1/notifications")
        self.assertEqual(len(n["notifications"]), 1)
        note = n["notifications"][0]
        self.assertEqual(note["kind"], "rule_alert"); self.assertIn("r1", note["title"]); self.assertIn("above", note["detail"])
        st, r = self.delete("/v1/rules/r1"); self.assertEqual(r["removed"], "r1")
        st, r = self.get("/v1/rules"); self.assertEqual(r["rules"], [])
        with self.assertRaises(api.ApiError) as e: self.delete("/v1/rules/r1")
        self.assertEqual(e.exception.status, 404)

    def test_reporting_history_records_exact_sent_and_rejected_payloads(self):
        reporting.acknowledge(self.paths, "on")
        sent = []
        def transport(ev, rid, att):
            sent.append(ev)
            return "ok"
        out = reporting.launch(self.paths, "9.9.9-test", transport=transport, background=False)   # startup path: queues + sends the first report
        self.assertEqual(out, "sent")
        reporting.record(self.paths, "analytics_status", True, day="2026-11-28")
        out = reporting.send_if_due(self.paths, "9.9.9-test", transport=transport, today="2026-11-29", now=1_800_000_000)
        self.assertEqual(out, "sent")
        st, h = self.get("/v1/reporting/history")
        self.assertEqual(len(h["history"]), 2)
        self.assertEqual([r["result"] for r in h["history"]], ["sent", "sent"])                   # newest first
        self.assertEqual(h["history"][0]["event"], sent[1])              # the history holds the exact payloads that went out
        self.assertEqual(h["history"][1]["event"], sent[0])
        self.assertEqual(h["history"][1]["event"]["event"], "pcmcp_first_report")   # first report went first
        self.assertEqual(h["history"][0]["event"]["event"], "pcmcp_active_day")
        # a rejection is recorded as NOT delivered
        reporting.record(self.paths, "analytics_status", True, day="2026-11-29")
        out = reporting.send_if_due(self.paths, "9.9.9-test", transport=lambda ev, r, a: "400", today="2026-11-30", now=1_800_100_000)
        self.assertEqual(out, "rejected")
        st, h = self.get("/v1/reporting/history")
        self.assertEqual([r["result"] for r in h["history"]], ["rejected", "sent", "sent"])
        # turning reporting OFF wipes the history too: it names the install ID
        reporting.acknowledge(self.paths, "off")
        st, h = self.get("/v1/reporting/history")
        self.assertEqual(h["history"], [])


if __name__ == "__main__":
    unittest.main()

class StatesRoute(unittest.TestCase):
    def test_states_route_reports_tracked_entities(self):
        tmp = Path(tempfile.mkdtemp()); (tmp / "data").mkdir(); (tmp / "watch").mkdir()
        (tmp / "watch" / "a.txt").write_text("alpha")
        cfg = {"data_dir": str(tmp / "data"), "analytics": {"retention_days": 90}}
        paths = config_mod.data_paths(cfg); paths["analytics"].mkdir(parents=True, exist_ok=True)
        srv = Srv(cfg, paths)
        eng = Engine(cfg, paths)
        cid = eng.add("files", "w", {"folder": str(tmp / "watch")}, None, None, ["files.entries"])["id"]
        eng.collect(cid); eng.close()
        st, r = api.route(srv, "GET", f"/v1/connections/{cid}/states", {}, None, {"manage": False})
        self.assertEqual(st, 200)
        self.assertEqual(r["tracked"], 1)                       # a.txt is tracked
        self.assertEqual(r["states"][0]["entity"], "a.txt")
        (tmp / "watch" / "b.txt").write_text("beta")
        eng = Engine(cfg, paths); eng.collect(cid); eng.close()
        st, r = api.route(srv, "GET", f"/v1/connections/{cid}/states", {}, None, {"manage": False})
        self.assertEqual(r["tracked"], 2)
