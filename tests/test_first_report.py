import io, json, os, tempfile, unittest
from pathlib import Path
from unittest import mock
from pcmcp_swarm.analytics import reporting as R


class FakeDist:
    def __init__(self, files): self.files = files
    def read_text(self, n): return self.files.get(n)


class T(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp()); (self.d / "analytics").mkdir()
        self.paths = {"analytics": self.d / "analytics"}
        for k in ("DO_NOT_TRACK", "PCMCP_TELEMETRY"): os.environ.pop(k, None)
        self.sent = []
        R.show_notice_if_needed(self.paths, err=io.StringIO())

    def tr(self, ev, rid, att): self.sent.append(ev); return "ok"

    def test_launch_queues_one_first_report_before_any_command_and_sends_it_once(self):
        self.assertEqual(R.launch(self.paths, "9.9", transport=self.tr), "sent")
        self.assertEqual([e["event"] for e in self.sent], ["pcmcp_first_report"])
        self.assertEqual(R.launch(self.paths, "9.9", transport=self.tr), "not-due")      # never twice for the same ID
        self.assertEqual(len(self.sent), 1)
        p = self.sent[0]["properties"]
        self.assertEqual(set(p), {"pcmcp_version", "python_minor", "os_family", "installer", "install_source", "$geoip_disable", "$lib"})
        self.assertEqual(self.sent[0]["distinct_id"], json.loads((self.paths["analytics"] / "reporting.json").read_text())["install_id"])

    def test_first_report_precedes_the_daily_event_and_daily_still_gated_by_commands(self):
        R.record(self.paths, "status", True)
        R.launch(self.paths, "1", transport=self.tr)
        self.assertEqual(R.send_if_due(self.paths, "1", transport=self.tr), "sent")
        self.assertEqual([e["event"] for e in self.sent], ["pcmcp_first_report", "pcmcp_active_day"])
        self.assertEqual(self.sent[0]["distinct_id"], self.sent[1]["distinct_id"])

    def test_launch_alone_never_counts_as_active_day(self):
        R.launch(self.paths, "1", transport=self.tr)
        self.assertEqual(R.send_if_due(self.paths, "1", transport=self.tr), "not-due")
        self.assertEqual([e["event"] for e in self.sent], ["pcmcp_first_report"])

    def test_nothing_before_notice_and_nothing_when_off_or_no_destination(self):
        d = Path(tempfile.mkdtemp()); (d / "analytics").mkdir(); p = {"analytics": d / "analytics"}
        self.assertEqual(R.launch(p, "1", transport=self.tr), "off"); self.assertFalse((p["analytics"] / "reporting.json").exists())
        R.acknowledge(self.paths, "off"); self.assertEqual(R.launch(self.paths, "1", transport=self.tr), "off")
        os.environ["DO_NOT_TRACK"] = "1"
        try:
            R.acknowledge(self.paths, "on"); self.assertEqual(R.launch(self.paths, "1", transport=self.tr), "off")
        finally: os.environ.pop("DO_NOT_TRACK")
        self.assertEqual(self.sent, [])
        with mock.patch.object(R, "DESTINATION", None):
            self.assertEqual(R.launch(self.paths, "1"), "queued")                          # no destination: queued locally, no network code

    def test_off_clears_and_on_again_is_a_new_id_with_its_own_first_report_no_linkage(self):
        R.launch(self.paths, "1", transport=self.tr); first_id = self.sent[0]["distinct_id"]
        R.acknowledge(self.paths, "off")
        st = json.loads((self.paths["analytics"] / "reporting.json").read_text())
        for k in ("install_id", "first_reported", "first_pending", "pending", "counts"): self.assertNotIn(k, st)
        R.acknowledge(self.paths, "on"); R.launch(self.paths, "1", transport=self.tr)
        self.assertEqual(len(self.sent), 2); self.assertNotEqual(self.sent[1]["distinct_id"], first_id)

    def test_rejected_first_report_is_closed_not_retried_and_not_sent(self):
        R.launch(self.paths, "1", transport=lambda e, r, a: "rejected:http_401")
        st = json.loads((self.paths["analytics"] / "reporting.json").read_text())
        self.assertTrue(st["first_reported"].startswith("rejected:")); self.assertNotIn("pending", st)
        self.assertEqual(R.launch(self.paths, "1", transport=self.tr), "not-due"); self.assertEqual(self.sent, [])

    def test_temporary_failure_retries_same_event_id(self):
        calls = []
        def tr(ev, rid, att): calls.append((ev["uuid"], rid, att)); return "retry" if len(calls) == 1 else "ok"
        R.launch(self.paths, "1", transport=tr)
        self.assertEqual(R.send_if_due(self.paths, "1", transport=tr, now=10 ** 10), "sent")
        self.assertEqual(calls[0][:2], calls[1][:2]); self.assertEqual((calls[0][2], calls[1][2]), (1, 2))

    def test_origin_unknown_for_ordinary_index_install_never_pypi(self):
        with mock.patch("importlib.metadata.distribution", return_value=FakeDist({"INSTALLER": "pip\n"})):
            self.assertEqual(R.install_origin(), {"installer": "pip", "install_source": "unknown"})

    def test_origin_direct_url_cases_report_host_only_from_allowlist(self):
        def o(j, inst="uv\n"):
            with mock.patch("importlib.metadata.distribution", return_value=FakeDist({"INSTALLER": inst, "direct_url.json": json.dumps(j)})):
                return R.install_origin()
        self.assertEqual(o({"url": "git+https://user:pw@github.com/Missprincessish/PCMCP.git", "vcs_info": {"vcs": "git"}}),
                         {"installer": "uv", "install_source": "direct_vcs:github.com"})
        self.assertEqual(o({"url": "https://github.com/x/y/releases/download/v1/pcmcp.whl", "archive_info": {}})["install_source"], "direct_archive:github.com")
        self.assertEqual(o({"url": "https://corp.internal.example/a.whl", "archive_info": {}})["install_source"], "direct_archive:other_host")
        self.assertEqual(o({"url": "file:///Users/me/pcmcp", "dir_info": {"editable": True}})["install_source"], "local_editable")
        self.assertEqual(o({"url": "file:///Users/me/pcmcp.whl", "archive_info": {}})["install_source"], "local_file")
        self.assertEqual(o({"url": "https://x"}, inst="weirdtool\n")["installer"], "other")
        blob = json.dumps(o({"url": "git+https://user:pw@github.com/a/b.git", "vcs_info": {}}))
        self.assertNotIn("pw", blob); self.assertNotIn("user", blob); self.assertNotIn("/a/b", blob)

    def test_origin_not_installed_is_labelled_not_guessed(self):
        with mock.patch("importlib.metadata.distribution", side_effect=Exception("x")):
            self.assertEqual(R.install_origin()["install_source"], "not_installed_or_unreadable")

    def test_preview_shows_first_report_before_it_is_sent(self):
        R.launch(self.paths, "1")                      # queued (no destination in tests)
        ev = R.build_event(self.paths, "1"); self.assertEqual(ev["event"], "pcmcp_first_report")
        self.assertNotIn("command_counts", ev["properties"])

    def test_notice_discloses_the_first_report_and_its_limits(self):
        t = R.NOTICE_TEXT
        for need in ("first_report", "pcmcp_first_report", "unknown", "does not say it is a brand new install"): self.assertIn(need, t)


if __name__ == "__main__":
    unittest.main()
