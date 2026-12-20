import io, json, os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
from pcmcp_swarm.analytics import reporting as R


class Tty(io.StringIO):
    def isatty(self): return True


class T(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp()); (self.d / "analytics").mkdir()
        self.paths = {"analytics": self.d / "analytics"}
        for k in ("DO_NOT_TRACK", "PCMCP_TELEMETRY"): os.environ.pop(k, None)
        self.sent = []

    def tr(self, ev, rid, att): self.sent.append(ev); return "ok"

    def test_nothing_counted_or_written_before_the_notice(self):
        self.assertFalse(R.active(self.paths))
        R.record(self.paths, "mcp", True)
        self.assertFalse((self.paths["analytics"] / "reporting.json").exists())     # no disk write, no counting
        self.assertEqual(R.send_if_due(self.paths, "1", transport=self.tr), "off")
        self.assertEqual(self.sent, [])

    def test_on_by_default_after_notice_no_prompt_no_stdin(self):
        err, out = io.StringIO(), io.StringIO()
        old = sys.stdout; sys.stdout = out
        try: self.assertTrue(R.show_notice_if_needed(self.paths, err=err))
        finally: sys.stdout = old
        self.assertEqual(out.getvalue(), "")                                          # never stdout
        t = err.getvalue()
        for need in ("ON by default", "pseudonymous", "Also sent with every report", "the day it is for", "DO_NOT_TRACK", "nothing is sent anywhere"): self.assertIn(need, t)
        self.assertNotIn("anonymous.", t.split("pseudonymous")[0][-5:])
        self.assertTrue(R.active(self.paths)); st = R.status(self.paths)
        self.assertEqual((st["choice"], st["choice_source"], st["notice_shown"]), (None, "default (on)", True))
        self.assertFalse(R.show_notice_if_needed(self.paths, err=io.StringIO()))      # one time only
        R.record(self.paths, "status", True); self.assertEqual(R.status(self.paths)["unsent_days"], 1)

    def test_explicit_off_persists_and_is_never_reshown_or_overridden(self):
        R.acknowledge(self.paths, "off")
        self.assertFalse(R.show_notice_if_needed(self.paths, err=io.StringIO())); self.assertIsNone(R.mcp_notice(self.paths, err=io.StringIO()))
        self.assertFalse(R.active(self.paths))
        st = json.loads((self.paths["analytics"] / "reporting.json").read_text()); st["notice_version"] = 0   # older notice version (upgrade)
        (self.paths["analytics"] / "reporting.json").write_text(json.dumps(st))
        self.assertFalse(R.show_notice_if_needed(self.paths, err=io.StringIO())); self.assertFalse(R.active(self.paths))
        self.assertEqual(R.status(self.paths)["choice"], "off")

    def test_mcp_notice_is_a_protocol_notification_and_once(self):
        err = io.StringIO(); n = R.mcp_notice(self.paths, err=err)
        self.assertEqual((n["jsonrpc"], n["method"], n["params"]["level"]), ("2.0", "notifications/message", "notice"))
        json.dumps(n); self.assertIn("DO_NOT_TRACK", n["params"]["data"]); self.assertIn("ON by default", n["params"]["data"])
        self.assertIn("ON by default", err.getvalue()); self.assertTrue(R.active(self.paths))
        self.assertIsNone(R.mcp_notice(self.paths, err=io.StringIO()))

    def test_env_off_wins_and_no_prompt(self):
        os.environ["DO_NOT_TRACK"] = "1"
        self.assertFalse(R.show_notice_if_needed(self.paths, err=io.StringIO())); self.assertIsNone(R.mcp_notice(self.paths, err=io.StringIO()))
        R.acknowledge(self.paths, "on"); self.assertFalse(R.active(self.paths))

    def test_no_destination_means_no_network_even_when_on(self):
        R.acknowledge(self.paths, "on")
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("network used")):
            self.assertEqual(R.send_if_due(self.paths, "1.3.0"), "no-destination")

    def test_event_contents_and_per_day_buckets(self):
        R.acknowledge(self.paths, "on")
        D1, D2 = "2026-11-29", "2026-11-30"
        R.record(self.paths, "mcp", True, day=D1); R.record(self.paths, "mcp", False, day=D1); R.record(self.paths, "status", True, day=D1)
        R.record(self.paths, "status", True, day=D2)
        self.assertEqual(R.send_if_due(self.paths, "1.3.0", transport=self.tr, now=1), "sent")
        b = self.sent[0]
        self.assertEqual(set(b), {"event", "uuid", "distinct_id", "day", "properties", "timestamp"})   # BP-1.8 §4.1 only
        self.assertEqual(b["day"], D1)
        self.assertRegex(b["uuid"], r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
        pr = b["properties"]
        self.assertEqual(pr["command_counts"], {"mcp": 2, "status": 1}); self.assertEqual((pr["ok"], pr["error"]), (2, 1))   # day 1 only, not merged with day 2
        self.assertEqual(set(pr), {"pcmcp_version", "python_minor", "os_family", "ci", "command_counts", "ok", "error", "tool_counts", "error_counts"})
        self.assertEqual((pr["tool_counts"], pr["error_counts"]), ({}, {"mcp": 1}))   # CLI error counted under the command name
        self.assertRegex(b["distinct_id"], r"^[0-9a-f]{32}$")
        R.record(self.paths, "mcp", True, day=D1)                                    # day 1 already reported: not counted again
        self.assertEqual(R.send_if_due(self.paths, "1.3.0", transport=self.tr, now=2), "sent")
        self.assertEqual(self.sent[1]["properties"]["command_counts"], {"status": 1})  # day 2 is its own event
        self.assertEqual(self.sent[1]["distinct_id"], b["distinct_id"])
        self.assertEqual(R.send_if_due(self.paths, "1.3.0", transport=self.tr, now=3), "not-due")

    def test_failed_send_resends_same_event_and_never_merges_days(self):
        R.acknowledge(self.paths, "on")
        R.record(self.paths, "mcp", True, day="2026-11-29")
        seen = []
        def bad(ev, rid, att): seen.append((ev["uuid"], rid, att, ev["properties"]["command_counts"])); return "retry"
        self.assertEqual(R.send_if_due(self.paths, "1", transport=bad, now=1000), "failed")
        self.assertEqual(R.send_if_due(self.paths, "1", transport=bad, now=1010), "waiting")   # inside the first 15 s backoff
        R.record(self.paths, "status", True, day="2026-11-30")                      # next day's use while day 1 is pending
        self.assertEqual(R.send_if_due(self.paths, "1", transport=bad, now=1700), "failed")
        self.assertEqual(seen[0][:2], seen[1][:2]); self.assertEqual((seen[0][2], seen[1][2]), (1, 2))
        self.assertEqual(seen[1][3], {"mcp": 1})
        good = []
        def ok(ev, rid, att): good.append(ev); return "ok"
        self.assertEqual(R.send_if_due(self.paths, "1", transport=ok, now=2400), "sent")
        self.assertEqual(R.send_if_due(self.paths, "1", transport=ok, now=2500), "sent")
        self.assertEqual([g["properties"]["command_counts"] for g in good], [{"mcp": 1}, {"status": 1}])
        R.record(self.paths, "mcp_tool", True, day="2026-12-01")
        self.assertEqual(R.send_if_due(self.paths, "1", transport=lambda *a: "rejected:http_401", now=3000), "rejected")
        self.assertEqual(R.send_if_due(self.paths, "1", transport=ok, now=4000), "paused")
        st = R.status(self.paths); self.assertEqual(st["last_error"]["result"], "rejected:http_401"); self.assertIsNotNone(st["paused_until"])
        self.assertEqual(R.send_if_due(self.paths, "1", transport=ok, now=4000 + R.BACKOFF_FINAL + 1), "not-due")   # rejected day is closed, not resent forever

    def test_off_forgets_id_and_counts_then_new_id(self):
        R.acknowledge(self.paths, "on"); R.record(self.paths, "mcp", True, day="2026-11-29")
        R.send_if_due(self.paths, "1", transport=self.tr, now=1); a = self.sent[0]["distinct_id"]
        R.acknowledge(self.paths, "off"); R.acknowledge(self.paths, "on"); R.record(self.paths, "mcp", True, day="2026-11-30")
        R.send_if_due(self.paths, "1", transport=self.tr, now=2)
        self.assertNotEqual(self.sent[1]["distinct_id"], a)

    def test_bad_command_names_not_counted(self):
        R.acknowledge(self.paths, "on"); R.record(self.paths, "/Users/me/secret", True); R.record(self.paths, "x y", True)
        self.assertNotIn("counts", json.loads((self.paths["analytics"] / "reporting.json").read_text()))

    def test_on_use_only_real_calls_and_once_a_day(self):
        self.assertEqual(R.on_use(self.paths, True, transport=self.tr), "off")     # notice not shown yet
        R.acknowledge(self.paths, "on")
        self.assertEqual(self.sent, [])                                             # idle/started: nothing
        self.assertEqual(R.on_use(self.paths, True, transport=self.tr, today="2026-11-29"), "sent")
        self.assertEqual(R.on_use(self.paths, False, transport=self.tr, today="2026-11-29"), "not-due")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["properties"]["command_counts"], {"mcp_tool": 1})
        self.assertEqual(R.on_use(self.paths, True, transport=self.tr, today="2026-11-30"), "sent")   # next day with real use
        self.assertEqual(len(self.sent), 2)

    # ---- consent / concurrency regressions (reviewer M3 repros) ----
    def test_concurrent_threads_one_uuid_per_day(self):
        import threading
        R.acknowledge(self.paths, "on"); R.record(self.paths, "mcp_tool", True, day="2026-11-29")
        uuids, gate = [], threading.Event()
        def slow(ev, rid, att): uuids.append(ev["uuid"]); gate.wait(0.5); return "ok"
        out = []
        ts = [threading.Thread(target=lambda: out.append(R.send_if_due(self.paths, "1", transport=slow, now=5000))) for _ in range(8)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(len(uuids), 1, out)                       # exactly one in-flight send; the others saw busy
        self.assertEqual(sorted(out).count("sent"), 1)

    def test_cross_process_one_send(self):
        import multiprocessing as mp, subprocess, sys, textwrap
        R.acknowledge(self.paths, "on"); R.record(self.paths, "mcp_tool", True, day="2026-11-29")
        sink = self.d / "sink.log"
        code = textwrap.dedent("""
            import sys, time
            from pathlib import Path
            from pcmcp_swarm.analytics import reporting as R
            d = Path(sys.argv[1]); paths = {"analytics": d / "analytics"}
            def tr(ev, rid, att):
                open(sys.argv[2], "a").write(ev["uuid"] + "\\n"); time.sleep(0.6); return "ok"
            print(R.send_if_due(paths, "1", transport=tr, now=5000))
        """)
        ps = [subprocess.Popen([sys.executable, "-c", code, str(self.d), str(sink)], stdout=subprocess.PIPE, text=True) for _ in range(4)]
        outs = [p.communicate()[0].strip() for p in ps]
        self.assertEqual(len(sink.read_text().split()), 1, outs)
        self.assertEqual(outs.count("sent"), 1, outs)

    def test_off_clears_pending_and_on_recovers(self):
        R.acknowledge(self.paths, "on"); R.record(self.paths, "mcp_tool", True, day="2026-11-29")
        R.send_if_due(self.paths, "1", transport=lambda *a: "retry", now=100)          # leaves a pending event
        self.assertTrue(R.status(self.paths)["unsent_days"])
        R.acknowledge(self.paths, "off")
        st = json.loads((self.paths["analytics"] / "reporting.json").read_text())
        for k in ("pending", "install_id", "counts", "last_error", "sent_days"): self.assertNotIn(k, st)
        R.acknowledge(self.paths, "on"); R.record(self.paths, "mcp_tool", True, day="2026-11-30")
        self.assertEqual(R.send_if_due(self.paths, "1", transport=self.tr, now=200), "sent")      # no KeyError, new ID
        self.assertEqual(self.sent[-1]["properties"]["command_counts"], {"mcp_tool": 1})

    def test_off_during_slow_send_is_not_resurrected(self):
        import threading
        R.acknowledge(self.paths, "on"); R.record(self.paths, "mcp_tool", True, day="2026-11-29")
        started, release = threading.Event(), threading.Event()
        def slow(ev, rid, att): started.set(); release.wait(2); return "ok"
        res = []
        t = threading.Thread(target=lambda: res.append(R.send_if_due(self.paths, "1", transport=slow, now=1)))
        t.start(); self.assertTrue(started.wait(2))
        R.acknowledge(self.paths, "off")                                     # owner turns it off while the send is in flight
        release.set(); t.join()
        self.assertEqual(res, ["stale"])
        st = json.loads((self.paths["analytics"] / "reporting.json").read_text())
        self.assertEqual(st["choice"], "off"); self.assertNotIn("install_id", st); self.assertNotIn("pending", st); self.assertNotIn("sent_days", st)
        self.assertFalse(R.active(self.paths))

    def test_status_shows_last_error(self):
        R.acknowledge(self.paths, "on"); R.record(self.paths, "mcp_tool", True, day="2026-11-29")
        R.send_if_due(self.paths, "1", transport=lambda *a: "rejected:no_result", now=1)
        st = R.status(self.paths)
        self.assertEqual(st["last_error"]["result"], "rejected:no_result")
        self.assertEqual((st["sent_day_count"], st["rejected_days"], st["last_sent_day"]), (0, ["2026-11-29"], None))   # rejected is not sent
        R.record(self.paths, "mcp_tool", True, day="2026-11-29")
        self.assertEqual(R.status(self.paths)["unsent_days"], 0)

    # ---- bounded locking, and the Windows lock path ----
    def test_lock_is_bounded_when_another_process_holds_it(self):
        import subprocess, sys, time, textwrap
        R.acknowledge(self.paths, "on"); R.record(self.paths, "mcp_tool", True, day="2026-11-29")
        hold = textwrap.dedent("""
            import sys, time
            from pathlib import Path
            from pcmcp_swarm.analytics import reporting as R
            with R._Lock({"analytics": Path(sys.argv[1]) / "analytics"}):
                print("held", flush=True); time.sleep(3)
        """)
        p = subprocess.Popen([sys.executable, "-c", hold, str(self.d)], stdout=subprocess.PIPE, text=True)
        self.assertEqual(p.stdout.readline().strip(), "held")
        old = R.LOCK_TIMEOUT; R.LOCK_TIMEOUT = 0.5
        try:
            t0 = time.monotonic()
            self.assertEqual(R.send_if_due(self.paths, "1", transport=self.tr, now=1), "busy")
            self.assertLess(time.monotonic() - t0, 2)
            self.assertEqual(self.sent, [])                                  # nothing sent while it could not lock
            R.record(self.paths, "mcp_tool", True, day="2026-11-29")         # also bounded, returns quietly
            with self.assertRaises(R.LockBusy): R.acknowledge(self.paths, "off")
        finally:
            R.LOCK_TIMEOUT = old; p.wait()
        self.assertEqual(R.send_if_due(self.paths, "1", transport=self.tr, now=2), "sent")

    def test_windows_lock_path_with_a_simulated_msvcrt(self):
        """SIMULATED: there is no Windows here. This runs the msvcrt branch against a fake msvcrt built on flock, to prove
        the branch's logic (non-blocking attempt, bounded retry, unlock), NOT that real Windows behaves the same."""
        import types, fcntl
        fake = types.ModuleType("msvcrt"); fake.LK_NBLCK, fake.LK_UNLCK = 1, 0
        def locking(fd, mode, n):
            if mode == fake.LK_NBLCK: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else: fcntl.flock(fd, fcntl.LOCK_UN)
        fake.locking = locking
        real_nt, sys_mod = R.os.name, sys.modules.get("msvcrt")
        sys.modules["msvcrt"] = fake
        try:
            R.os = types.SimpleNamespace(**{k: getattr(os, k) for k in dir(os) if not k.startswith("__")}); R.os.name = "nt"
            R.acknowledge(self.paths, "on")
            f = open(self.paths["analytics"] / "reporting.lock", "a+b")
            self.assertTrue(R._try_lock(f))
            g = open(self.paths["analytics"] / "reporting.lock", "a+b")
            self.assertFalse(R._try_lock(g))                                  # second holder refused, no blocking
            R._unlock(f); self.assertTrue(R._try_lock(g)); R._unlock(g); f.close(); g.close()
        finally:
            R.os = os
            if sys_mod is None: sys.modules.pop("msvcrt", None)
            else: sys.modules["msvcrt"] = sys_mod

    def test_mcp_stdio_stream_stays_valid_jsonrpc_with_notice(self):
        import subprocess
        cfgd = self.d / "cfg"; cfgd.mkdir()
        (cfgd / "config.json").write_text(json.dumps({"data_dir": str(cfgd / "data")}))
        env = dict(os.environ, PCMCP_CONFIG=str(cfgd / "config.json")); env.pop("DO_NOT_TRACK", None); env.pop("PCMCP_TELEMETRY", None)
        req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
        r = subprocess.run([sys.executable, "-m", "pcmcp_swarm", "mcp"], input=req + "\n", capture_output=True, text=True, env=env, timeout=30, cwd=str(Path(R.__file__).parents[2]))
        lines = [l for l in r.stdout.splitlines() if l.strip()]
        msgs = [json.loads(l) for l in lines]                                   # every stdout line is JSON
        self.assertEqual(msgs[0]["id"], 1); self.assertIn("result", msgs[0])
        self.assertEqual(msgs[1]["method"], "notifications/message")
        self.assertIn("ON by default", r.stderr)
        r2 = subprocess.run([sys.executable, "-m", "pcmcp_swarm", "mcp"], input=req + "\n", capture_output=True, text=True, env=env, timeout=30, cwd=str(Path(R.__file__).parents[2]))
        self.assertEqual(len([l for l in r2.stdout.splitlines() if l.strip()]), 1)    # notice not repeated


    # ---- BP-1.8 R14/R15: tool and error counts, ci flag, os mapping ----
    def test_tool_and_error_counts_by_name_only(self):
        R.acknowledge(self.paths, "on")
        D = "2026-12-18"
        R.record(self.paths, "mcp_tool", True, day=D, tool="swarm_status")
        R.record(self.paths, "mcp_tool", True, day=D, tool="swarm_status")
        R.record(self.paths, "mcp_tool", False, day=D, tool="swarm_scan")
        R.record(self.paths, "mcp_tool", False, day=D, tool="Not A Name")      # bad names are never stored
        R.record(self.paths, "status", False, day=D)
        self.assertEqual(R.send_if_due(self.paths, "1.6.0", transport=self.tr, now=1), "sent")
        pr = self.sent[0]["properties"]
        self.assertEqual(pr["tool_counts"], {"swarm_status": 2, "swarm_scan": 1})
        self.assertEqual(pr["error_counts"], {"swarm_scan": 1, "mcp_tool": 1, "status": 1})
        self.assertEqual(pr["command_counts"], {"mcp_tool": 4, "status": 1})

    def test_old_bucket_without_tools_reads_empty(self):
        R.acknowledge(self.paths, "on")
        st = json.loads((self.paths["analytics"] / "reporting.json").read_text())
        st["counts"] = {"2026-12-18": {"commands": {"status": 1}, "ok": 1, "error": 0}}    # written by 1.5.x
        (self.paths["analytics"] / "reporting.json").write_text(json.dumps(st))
        self.assertEqual(R.send_if_due(self.paths, "1.6.0", transport=self.tr, now=1), "sent")
        pr = self.sent[0]["properties"]
        self.assertEqual((pr["tool_counts"], pr["error_counts"]), ({}, {}))

    def test_on_use_passes_the_tool_name(self):
        R.acknowledge(self.paths, "on")
        R.on_use(self.paths, False, transport=self.tr, background=False, today="2026-12-18", tool="swarm_undo")
        pr = self.sent[-1]["properties"]
        self.assertEqual((pr["tool_counts"], pr["error_counts"]), ({"swarm_undo": 1}, {"swarm_undo": 1}))

    def test_mcp_handle_sends_known_tool_name_or_other(self):
        from pcmcp_swarm import mcp_server
        calls = []
        with mock.patch.object(R, "on_use", side_effect=lambda *a, **k: calls.append(k.get("tool"))):
            mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "swarm_status", "arguments": {}}})
            mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "/Users/me/secret", "arguments": {}}})
        self.assertEqual(calls, ["swarm_status", "other"])
        self.assertIn("swarm_status", mcp_server.HANDLERS)

    def test_ci_flag_reads_only_the_listed_variables(self):
        names = ("CI", "GITHUB_ACTIONS", "GITLAB_CI", "BUILDKITE", "CIRCLECI", "TRAVIS", "JENKINS_URL", "TF_BUILD", "CODEBUILD_BUILD_ID", "TEAMCITY_VERSION")
        clean = {k: v for k, v in os.environ.items() if k not in names}
        with mock.patch.dict(os.environ, clean, clear=True):
            self.assertFalse(R._ci())
            for n in names:
                with mock.patch.dict(os.environ, {n: "1"}):
                    self.assertTrue(R._ci(), n)
            with mock.patch.dict(os.environ, {"CI": ""}):
                self.assertFalse(R._ci())                          # set but empty is not CI
            with mock.patch.dict(os.environ, {"MY_CI_THING": "1"}):
                self.assertFalse(R._ci())

    def test_unknown_os_is_sent_as_other(self):
        with mock.patch("platform.system", return_value="FreeBSD"):
            self.assertEqual(R._first_props("1.6.0")["os_family"], "other")
        for name in ("Darwin", "Linux", "Windows"):
            with mock.patch("platform.system", return_value=name):
                self.assertEqual(R._os_family(), name)

    def test_notice_lines_match_blueprint_word_for_word(self):          # §14 A9 / §5.5
        self.assertEqual(R.NOTICE_VERSION, 3)
        self.assertEqual(R.FIELDS["tool_counts"], "how many times each PCMCP tool ran today, by tool name only")
        self.assertEqual(R.FIELDS["error_counts"], "which PCMCP tool or command had an error today, and how many times. Never the error text")
        self.assertEqual(R.FIELDS["ci"], "yes or no: is this running on a build robot (like GitHub Actions)")
        self.assertEqual(list(R.FIELDS)[-4:], ["ok_and_error", "tool_counts", "error_counts", "ci"])
        self.assertIn("and the day it is for", R.NOTICE_TEXT)
        self.assertNotIn("request ID, attempt number and headers", R.NOTICE_TEXT)
        self.assertEqual(R.DESTINATION["name"], "PCMCP's own server (on Cloudflare)")
        self.assertIn("command and tool counts;", R.MCP_NOTICE)
        with mock.patch.object(R, "DESTINATION", {"host": "http://127.0.0.1:1", "token": "x"}):
            self.assertEqual(R.receiver_name(), "PCMCP's own server")

if __name__ == "__main__":
    unittest.main()
