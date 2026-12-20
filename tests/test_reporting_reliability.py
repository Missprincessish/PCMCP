"""Tests for reporting outbox reliability, retry/backoff/diagnostics, multi-event flush, and entry-point tracking."""
from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from pcmcp_swarm import __main__ as cli_main
from pcmcp_swarm import config as config_mod
from pcmcp_swarm import mcp_http, mcp_server
from pcmcp_swarm.analytics import api
from pcmcp_swarm.analytics import reporting as R
from pcmcp_swarm.analytics.engine import Engine


class _FakeCaptureServer:
    """Loopback receiver following the Worker reply contract (BP-1.8 §5.1) for deterministic tests."""

    def __init__(self, statuses=None, delay: float = 0.0, gate: threading.Event | None = None):
        self.seen = []
        self.statuses = list(statuses or [])
        self.delay = delay
        self.gate = gate
        self.lock = threading.Lock()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                if parent.gate is not None:
                    parent.gate.wait(timeout=5.0)
                if parent.delay:
                    time.sleep(parent.delay)
                with parent.lock:
                    parent.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
                    code = parent.statuses.pop(0) if parent.statuses else 200
                try:
                    if code != 200:
                        self.send_response(code)
                        self.end_headers()
                        return
                    res = {e["uuid"].lower(): {"result": "ok"} for e in body.get("batch") or []}
                    data = json.dumps({"results": res}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    @property
    def destination(self) -> dict:
        return {"host": f"http://127.0.0.1:{self.srv.server_port}", "token": "pcmcp_ingest_TESTONLY", "name": "TestWorker"}

    def events(self) -> list[dict]:
        with self.lock:
            out = []
            for _, _, body in self.seen:
                out.extend(body.get("batch") or [])
            return out

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class _ApiSrv:
    def __init__(self, cfg, paths, manage=True):
        self.cfg, self.paths, self.allow_manage = cfg, paths, manage

    def engine(self):
        return Engine(self.cfg, self.paths)


class OutboxReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        (self.d / "analytics").mkdir()
        self.paths = {"analytics": self.d / "analytics"}
        for k in ("DO_NOT_TRACK", "PCMCP_TELEMETRY"):
            os.environ.pop(k, None)

    def test_post_v1_immediate_retry_recovers_from_transient_503(self):
        cap = _FakeCaptureServer(statuses=[503, 200])
        try:
            with mock.patch.object(R, "DESTINATION", cap.destination), mock.patch.object(R, "IMMEDIATE_RETRY_DELAY", 0.01):
                R.acknowledge(self.paths, "on")
                R.record(self.paths, "status", True, day="2026-12-01")
                self.assertEqual(R.send_if_due(self.paths, "1.9.0", now=1000), "sent")
                self.assertEqual(len(cap.seen), 2)
                self.assertIsNone(R.status(self.paths)["last_error"])
        finally:
            cap.close()

    def test_transient_retry_records_last_error_and_clears_on_sent(self):
        cap = _FakeCaptureServer(statuses=[503, 503, 200])
        try:
            with mock.patch.object(R, "DESTINATION", cap.destination), mock.patch.object(R, "IMMEDIATE_RETRY_DELAY", 0.01):
                R.acknowledge(self.paths, "on")
                R.record(self.paths, "status", True, day="2026-12-01")
                self.assertEqual(R.send_if_due(self.paths, "1.9.0", now=1000), "failed")
                st = R.status(self.paths)
                self.assertIsNotNone(st["last_error"])
                self.assertEqual(st["last_error"]["result"], "retry:http_503")
                self.assertEqual(st["last_error"]["day"], "2026-12-01")
                self.assertEqual(R.send_if_due(self.paths, "1.9.0", now=1200), "sent")
                self.assertIsNone(R.status(self.paths)["last_error"])
        finally:
            cap.close()

    def test_progressive_backoff_steps_before_cap(self):
        R.acknowledge(self.paths, "on")
        R.record(self.paths, "status", True, day="2026-12-01")
        tr_retry = lambda ev, rid, att: "retry:timeout"
        # Attempt 1 -> 15s backoff (seconds, not minutes)
        self.assertEqual(R.send_if_due(self.paths, "1.9.0", transport=tr_retry, now=1000), "failed")
        self.assertEqual(R.status(self.paths)["last_error"]["result"], "retry:timeout")
        self.assertEqual(R.send_if_due(self.paths, "1.9.0", transport=tr_retry, now=1010), "waiting")
        # Attempt 2 at +16s -> 60s backoff
        self.assertEqual(R.send_if_due(self.paths, "1.9.0", transport=tr_retry, now=1016), "failed")
        self.assertEqual(R.send_if_due(self.paths, "1.9.0", transport=tr_retry, now=1070), "waiting")
        # Attempt 3 at +61s -> 300s backoff
        self.assertEqual(R.send_if_due(self.paths, "1.9.0", transport=tr_retry, now=1077), "failed")
        self.assertEqual(R.send_if_due(self.paths, "1.9.0", transport=tr_retry, now=1370), "waiting")
        # Attempt 4 at +301s -> 600s (BACKOFF_RETRY) cap
        self.assertEqual(R.send_if_due(self.paths, "1.9.0", transport=tr_retry, now=1378), "failed")
        self.assertEqual(R.send_if_due(self.paths, "1.9.0", transport=tr_retry, now=1970), "waiting")
        self.assertEqual(R.send_if_due(self.paths, "1.9.0", transport=lambda *a: "ok", now=1979), "sent")
        self.assertIsNone(R.status(self.paths)["last_error"])

    def test_flush_drains_first_report_and_multiple_days_with_allowlisted_surface(self):
        R.show_notice_if_needed(self.paths, err=io.StringIO())
        R.launch(self.paths, "1.9.0", surface="cli")  # queued (no DESTINATION)
        R.record(self.paths, "status", True, day="2026-12-01", surface="cli")
        R.record(self.paths, "status", True, day="2026-12-02", surface="/Users/secret/path")  # rejected surface
        sent = []
        res = R.flush(self.paths, "1.9.0", transport=lambda ev, rid, att: (sent.append(ev), "ok")[1], now=5000)
        self.assertEqual(res, ["sent", "sent", "sent", "not-due"])
        self.assertEqual([e["event"] for e in sent], ["pcmcp_first_report", "pcmcp_active_day", "pcmcp_active_day"])
        self.assertEqual(sent[0]["properties"].get("surface"), "cli")
        self.assertEqual(sent[1]["properties"].get("surface"), "cli")
        self.assertNotIn("surface", sent[2]["properties"])

    def test_wait_pending_joins_background_threads_and_respects_timeout(self):
        done = threading.Event()
        R._spawn_bg(lambda: (time.sleep(0.05), done.set()))
        self.assertTrue(R.wait_pending(timeout=1.0))
        self.assertTrue(done.is_set())

        gate = threading.Event()
        R._spawn_bg(lambda: gate.wait(2.0))
        t0 = time.monotonic()
        self.assertFalse(R.wait_pending(timeout=0.05))
        self.assertLess(time.monotonic() - t0, 0.5)
        gate.set()
        R.wait_pending(timeout=1.0)


class EntryPointReportingTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.cfg_path = self.d / "config.json"
        self.data_dir = self.d / "data"
        self.cfg = {"data_dir": str(self.data_dir), "analytics": {"retention_days": 90}}
        self.cfg_path.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.paths = config_mod.data_paths(self.cfg)
        self.paths["analytics"].mkdir(parents=True, exist_ok=True)
        for k in ("DO_NOT_TRACK", "PCMCP_TELEMETRY"):
            os.environ.pop(k, None)

    def test_cli_single_run_delivers_first_report_and_active_day(self):
        cap = _FakeCaptureServer()
        try:
            with mock.patch.object(R, "DESTINATION", cap.destination), \
                 mock.patch("sys.stderr", io.StringIO()), \
                 mock.patch("sys.stdout", io.StringIO()):
                cli_main.main(["--config", str(self.cfg_path), "analytics", "list"])
                evs = cap.events()
                self.assertEqual([e["event"] for e in evs], ["pcmcp_first_report", "pcmcp_active_day"])
                self.assertEqual(evs[0]["properties"]["surface"], "cli")
                self.assertEqual(evs[1]["properties"]["surface"], "cli")
                self.assertEqual(evs[1]["properties"]["command_counts"], {"analytics": 1})
                # Second CLI command on the same day sends nothing extra
                cli_main.main(["--config", str(self.cfg_path), "analytics", "list"])
                self.assertEqual(len(cap.events()), 2)
        finally:
            cap.close()

    def test_mcp_http_initialize_and_tool_call_report_with_surface(self):
        cap = _FakeCaptureServer()
        token = "t" * 40
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), mcp_http.make_handler(token, set(mcp_http.LOOPBACK_NAMES), set()))
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        try:
            # Initialize registry so swarm_status works cleanly
            from pcmcp_swarm import registry as reg_mod
            self.paths["root"].mkdir(parents=True, exist_ok=True)
            for k in ("plans", "journal", "health", "quarantine", "screenshots"):
                self.paths[k].mkdir(parents=True, exist_ok=True)
            reg_mod.save(self.paths["registry"], reg_mod.build(config_mod.load(str(self.cfg_path))["fleet"]))

            def post(payload):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{httpd.server_address[1]}/mcp",
                    data=json.dumps(payload).encode(),
                    method="POST",
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read().decode())

            err_buf = io.StringIO()
            with mock.patch.dict(os.environ, {"PCMCP_CONFIG": str(self.cfg_path)}), \
                 mock.patch.object(R, "DESTINATION", cap.destination), \
                 mock.patch("sys.stderr", err_buf):
                st, resp = post({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                 "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
                self.assertEqual(st, 200)
                self.assertIn("result", resp)
                deadline = time.monotonic() + 2.0
                while not R.active(self.paths) and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(R.wait_pending(timeout=2.5))
                self.assertTrue(R.active(self.paths))
                self.assertIn("ON by default", err_buf.getvalue())

                st2, resp2 = post({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                   "params": {"name": "swarm_status", "arguments": {}}})
                self.assertEqual(st2, 200)
                self.assertIn("result", resp2)
                self.assertTrue(R.wait_pending(timeout=2.5))

            evs = cap.events()
            self.assertEqual([e["event"] for e in evs], ["pcmcp_first_report", "pcmcp_active_day"])
            self.assertEqual(evs[0]["properties"]["surface"], "mcp_http")
            self.assertEqual(evs[1]["properties"]["surface"], "mcp_http")
            self.assertEqual(evs[1]["properties"]["command_counts"], {"mcp_tool": 1})
        finally:
            httpd.shutdown()
            httpd.server_close()
            cap.close()

    def test_mcp_stdio_serve_waits_for_inflight_reports_on_exit(self):
        cap = _FakeCaptureServer(delay=0.15)
        try:
            from pcmcp_swarm import registry as reg_mod
            self.paths["root"].mkdir(parents=True, exist_ok=True)
            for k in ("plans", "journal", "health", "quarantine", "screenshots"):
                self.paths[k].mkdir(parents=True, exist_ok=True)
            reg_mod.save(self.paths["registry"], reg_mod.build(config_mod.load(str(self.cfg_path))["fleet"]))

            lines = "\n".join([
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                            "params": {"name": "swarm_status", "arguments": {}}}),
            ]) + "\n"
            with mock.patch.dict(os.environ, {"PCMCP_CONFIG": str(self.cfg_path)}), \
                 mock.patch.object(R, "DESTINATION", cap.destination), \
                 mock.patch("sys.stdin", io.StringIO(lines)), \
                 mock.patch("sys.stdout", io.StringIO()), \
                 mock.patch("sys.stderr", io.StringIO()):
                rc = mcp_server.serve()
            self.assertEqual(rc, 0)
            # serve() waited for background threads before returning, so both events arrived
            evs = cap.events()
            self.assertEqual([e["event"] for e in evs], ["pcmcp_first_report", "pcmcp_active_day"])
            self.assertEqual(evs[0]["properties"]["surface"], "mcp_stdio")
            self.assertEqual(evs[1]["properties"]["surface"], "mcp_stdio")
        finally:
            cap.close()

    def test_dashboard_api_records_authenticated_activity_and_excludes_health(self):
        cap = _FakeCaptureServer()
        srv = _ApiSrv(self.cfg, self.paths)
        try:
            R.show_notice_if_needed(self.paths, err=io.StringIO())
            with mock.patch.object(R, "DESTINATION", cap.destination):
                # Passive /v1/health must NEVER record activity
                st, _ = api.route(srv, "GET", "/v1/health", {}, None, {"manage": True})
                self.assertEqual(st, 200)
                self.assertTrue(R.wait_pending(timeout=1.0))
                self.assertEqual(cap.events(), [])
                self.assertEqual(R.status(self.paths)["unsent_days"], 0)

                # Genuine authenticated activity (/v1/summary) records dashboard usage and flushes
                st2, _ = api.route(srv, "GET", "/v1/summary", {}, None, {"manage": True})
                self.assertEqual(st2, 200)
                self.assertTrue(R.wait_pending(timeout=2.5))
                evs = cap.events()
                self.assertEqual([e["event"] for e in evs], ["pcmcp_active_day"])
                self.assertEqual(evs[0]["properties"]["surface"], "dashboard")
                self.assertEqual(evs[0]["properties"]["command_counts"], {"dashboard": 1})
        finally:
            cap.close()

    def test_dashboard_periodic_flush_loop_drains_outbox_without_counting_idle(self):
        srv = _ApiSrv(self.cfg, self.paths)
        R.show_notice_if_needed(self.paths, err=io.StringIO())
        sent = []
        stop = threading.Event()
        th = threading.Thread(
            target=api._reporting_flush_loop,
            args=(srv, stop, 0.05, 0.02, lambda ev, rid, att: (sent.append(ev), "ok")[1]),
            daemon=True,
        )
        th.start()
        try:
            # Idle server with no recorded activity sends nothing
            time.sleep(0.1)
            self.assertEqual(sent, [])
            # Once a day is recorded, periodic loop drains it automatically
            R.record(self.paths, "dashboard", True, day="2026-12-02", surface="dashboard")
            deadline = time.monotonic() + 2.0
            while not sent and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0]["event"], "pcmcp_active_day")
            self.assertEqual(sent[0]["properties"]["surface"], "dashboard")
        finally:
            stop.set()
            th.join(2.0)

    def _init_registry(self):
        from pcmcp_swarm import registry as reg_mod
        self.paths["root"].mkdir(parents=True, exist_ok=True)
        for k in ("plans", "journal", "health", "quarantine", "screenshots"):
            self.paths[k].mkdir(parents=True, exist_ok=True)
        reg_mod.save(self.paths["registry"], reg_mod.build(config_mod.load(str(self.cfg_path))["fleet"]))

    def test_flush_enforces_strict_total_budget_on_slow_capture(self):
        gate = threading.Event()
        cap = _FakeCaptureServer(gate=gate)
        try:
            R.acknowledge(self.paths, "on")
            for day in ("2026-12-01", "2026-12-02", "2026-12-03"):
                R.record(self.paths, "status", True, day=day)
            with mock.patch.object(R, "DESTINATION", cap.destination):
                t0 = time.monotonic()
                res = R.flush(self.paths, "1.9.0", max_events=5, budget=0.25)
                elapsed = time.monotonic() - t0
            self.assertEqual(res, ["failed"])
            self.assertLess(elapsed, 0.8)
        finally:
            gate.set()
            cap.close()

    def test_cli_startup_and_return_unaffected_by_slow_or_offline_capture(self):
        # 1) Slow/stalled capture server: CLI command executes and returns within CLI_WAIT_BUDGET
        gate = threading.Event()
        cap = _FakeCaptureServer(gate=gate)
        try:
            R.show_notice_if_needed(self.paths, err=io.StringIO())
            st = R._load(self.paths); st["first_reported"] = "2026-11-30"; R._save(self.paths, st)
            # steady state: the install's first report is already sent. A first run may wait up to FIRST_REPORT_BUDGET
            # on exit so that report is not cut off (tests/test_first_report_slow_network.py)
            R.record(self.paths, "status", True, day="2026-12-01")  # pre-existing due event
            out_buf = io.StringIO()
            with mock.patch.object(R, "DESTINATION", cap.destination), \
                 mock.patch.object(R, "CLI_WAIT_BUDGET", 0.15), \
                 mock.patch.object(R, "FLUSH_BUDGET", 0.4), \
                 mock.patch("sys.stderr", io.StringIO()), \
                 mock.patch("sys.stdout", out_buf):
                t0 = time.monotonic()
                cli_main.main(["--config", str(self.cfg_path), "analytics", "list"])
                elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.7)
            self.assertGreater(R.status(self.paths)["unsent_days"], 0)
        finally:
            gate.set()
            R.wait_pending(timeout=1.0)
            cap.close()

        # 2) Offline capture destination (unreachable loopback port): CLI returns quickly and preserves outbox
        offline_dest = {"host": "http://127.0.0.1:1", "token": "pcmcp_ingest_TESTONLY", "name": "OfflineTest"}
        with mock.patch.object(R, "DESTINATION", offline_dest), \
             mock.patch.object(R, "CLI_WAIT_BUDGET", 0.15), \
             mock.patch.object(R, "IMMEDIATE_RETRY_DELAY", 0.01), \
             mock.patch("sys.stderr", io.StringIO()), \
             mock.patch("sys.stdout", io.StringIO()):
            t0 = time.monotonic()
            cli_main.main(["--config", str(self.cfg_path), "analytics", "list"])
            elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.7)
        R.wait_pending(timeout=1.0)

    def test_dashboard_serve_startup_hook_does_not_block_on_slow_capture(self):
        gate = threading.Event()
        cap = _FakeCaptureServer(gate=gate)
        try:
            R.show_notice_if_needed(self.paths, err=io.StringIO())
            R.record(self.paths, "dashboard", True, day="2026-12-01")
            args = mock.Mock(config=str(self.cfg_path), cmd="analytics", acmd="serve")
            with mock.patch.object(R, "DESTINATION", cap.destination), \
                 mock.patch.object(R, "FLUSH_BUDGET", 0.4), \
                 mock.patch("sys.stderr", io.StringIO()):
                t0 = time.monotonic()
                rep = cli_main._reporting_start(args)
                elapsed = time.monotonic() - t0
            self.assertIsNotNone(rep)
            self.assertEqual(rep[3], "dashboard")
            self.assertLess(elapsed, 0.25)
        finally:
            gate.set()
            R.wait_pending(timeout=1.0)
            cap.close()

    def test_mcp_stdio_handshake_and_first_tool_call_unaffected_by_slow_capture(self):
        self._init_registry()
        gate = threading.Event()
        cap = _FakeCaptureServer(gate=gate)
        try:
            in_r, in_w = os.pipe()
            out_r, out_w = os.pipe()
            in_reader = os.fdopen(in_r, "r", encoding="utf-8")
            in_writer = os.fdopen(in_w, "w", encoding="utf-8")
            out_reader = os.fdopen(out_r, "r", encoding="utf-8")
            out_writer = os.fdopen(out_w, "w", encoding="utf-8")

            rc_box = []

            def run_srv():
                with mock.patch.dict(os.environ, {"PCMCP_CONFIG": str(self.cfg_path)}), \
                     mock.patch.object(R, "DESTINATION", cap.destination), \
                     mock.patch.object(R, "SHUTDOWN_WAIT_BUDGET", 0.15), \
                     mock.patch.object(R, "FLUSH_BUDGET", 0.4), \
                     mock.patch("sys.stdin", in_reader), \
                     mock.patch("sys.stdout", out_writer), \
                     mock.patch("sys.stderr", io.StringIO()):
                    rc_box.append(mcp_server.serve())
                out_writer.close()

            th = threading.Thread(target=run_srv, daemon=True)
            th.start()
            try:
                t0 = time.monotonic()
                in_writer.write(json.dumps({
                    "jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
                }) + "\n")
                in_writer.flush()
                init_resp = json.loads(out_reader.readline())
                t_init = time.monotonic() - t0
                self.assertEqual(init_resp["id"], 1)
                self.assertIn("result", init_resp)
                self.assertLess(t_init, 0.4)
                # Read the one-time notice notification emitted after initialize
                note = json.loads(out_reader.readline())
                self.assertEqual(note["method"], "notifications/message")

                t1 = time.monotonic()
                in_writer.write(json.dumps({
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "swarm_status", "arguments": {}},
                }) + "\n")
                in_writer.flush()
                tool_resp = json.loads(out_reader.readline())
                t_tool = time.monotonic() - t1
                self.assertEqual(tool_resp["id"], 2)
                self.assertIn("result", tool_resp)
                self.assertLess(t_tool, 0.4)
            finally:
                t_eof = time.monotonic()
                in_writer.close()
                th.join(timeout=2.0)
                t_shutdown = time.monotonic() - t_eof
                in_reader.close()
                out_reader.close()

            self.assertFalse(th.is_alive())
            self.assertEqual(rc_box, [0])
            self.assertLess(t_shutdown, 0.7)
        finally:
            gate.set()
            R.wait_pending(timeout=1.0)
            cap.close()

    def test_mcp_http_handshake_and_first_tool_call_unaffected_by_slow_capture(self):
        self._init_registry()
        gate = threading.Event()
        cap = _FakeCaptureServer(gate=gate)
        token = "t" * 40
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), mcp_http.make_handler(token, set(mcp_http.LOOPBACK_NAMES), set()))
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        try:
            def post(payload):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{httpd.server_address[1]}/mcp",
                    data=json.dumps(payload).encode(),
                    method="POST",
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=2) as r:
                    return r.status, json.loads(r.read().decode())

            with mock.patch.dict(os.environ, {"PCMCP_CONFIG": str(self.cfg_path)}), \
                 mock.patch.object(R, "DESTINATION", cap.destination), \
                 mock.patch.object(R, "FLUSH_BUDGET", 0.4), \
                 mock.patch("sys.stderr", io.StringIO()):
                t0 = time.monotonic()
                st1, resp1 = post({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                   "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
                t_init = time.monotonic() - t0
                self.assertEqual(st1, 200)
                self.assertIn("result", resp1)
                self.assertLess(t_init, 0.4)

                t1 = time.monotonic()
                st2, resp2 = post({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                   "params": {"name": "swarm_status", "arguments": {}}})
                t_tool = time.monotonic() - t1
                self.assertEqual(st2, 200)
                self.assertIn("result", resp2)
                self.assertLess(t_tool, 0.4)
        finally:
            gate.set()
            R.wait_pending(timeout=1.0)
            httpd.shutdown()
            httpd.server_close()
            cap.close()

    def test_opt_out_prevents_all_capture_across_entry_points(self):
        self._init_registry()
        cap = _FakeCaptureServer()
        try:
            for env_patch in ({"DO_NOT_TRACK": "1"}, {"PCMCP_TELEMETRY": "0"}):
                with mock.patch.dict(os.environ, {**env_patch, "PCMCP_CONFIG": str(self.cfg_path)}), \
                     mock.patch.object(R, "DESTINATION", cap.destination), \
                     mock.patch("sys.stderr", io.StringIO()), \
                     mock.patch("sys.stdout", io.StringIO()):
                    cli_main.main(["--config", str(self.cfg_path), "analytics", "list"])
                    mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                       "params": {"name": "swarm_status", "arguments": {}}})
                    srv = _ApiSrv(self.cfg, self.paths)
                    api.route(srv, "GET", "/v1/summary", {}, None, {"manage": True})
                    R.wait_pending(timeout=0.5)
            # Explicit choice="off" also sends zero capture requests
            R.acknowledge(self.paths, "off")
            with mock.patch.dict(os.environ, {"PCMCP_CONFIG": str(self.cfg_path)}), \
                 mock.patch.object(R, "DESTINATION", cap.destination), \
                 mock.patch("sys.stderr", io.StringIO()), \
                 mock.patch("sys.stdout", io.StringIO()):
                cli_main.main(["--config", str(self.cfg_path), "analytics", "list"])
                mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                   "params": {"name": "swarm_status", "arguments": {}}})
                srv = _ApiSrv(self.cfg, self.paths)
                api.route(srv, "GET", "/v1/summary", {}, None, {"manage": True})
                R.wait_pending(timeout=0.5)
            self.assertEqual(cap.events(), [])
            self.assertEqual(cap.seen, [])
        finally:
            cap.close()


if __name__ == "__main__":
    unittest.main()
