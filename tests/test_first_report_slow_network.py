"""Regression: a fresh install's first usage report must survive a slow first connection.

Reported 2026-12-14: `pip install pcmcp` (1.5.0) in a clean venv, run one command -> the first report timed out
and was parked for 10 minutes instead of being sent. These tests use real module timeouts (nothing patched except the
destination, which points at a loopback mock), so they fail if the timeout or the in-run retry is cut back again.
No live network: the receiver is 127.0.0.1 only.
"""
from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from pcmcp_swarm import __main__ as cli_main
from pcmcp_swarm import config as config_mod
from pcmcp_swarm.analytics import reporting as R


class _SlowFirstReceiver:
    """Loopback capture-v1 receiver. The first `slow_requests` POSTs wait `delay` seconds before answering (a cold DNS/TLS/
    proxy path); later POSTs answer at once. Every POST answers ok for its events."""

    def __init__(self, delay: float, slow_requests: int = 1):
        self.delay, self.slow_left = delay, slow_requests
        self.attempts, self.stored = [], []
        self.lock = threading.Lock()
        parent = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                with parent.lock:
                    slow = parent.slow_left > 0
                    parent.slow_left -= 1
                    parent.attempts.append(time.monotonic())
                if slow:
                    time.sleep(parent.delay)
                data = json.dumps({"results": {e["uuid"].lower(): {"result": "ok"} for e in body.get("batch") or []}}).encode()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    with parent.lock:
                        parent.stored.extend(e["event"] for e in body.get("batch") or [])
                except OSError:
                    pass          # the client already gave up on this request

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    @property
    def destination(self):
        return {"host": f"http://127.0.0.1:{self.srv.server_port}", "token": "pcmcp_ingest_TESTONLY", "name": "LoopbackMock"}

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class FirstReportSlowNetworkTests(unittest.TestCase):
    def setUp(self):
        for k in ("DO_NOT_TRACK", "PCMCP_TELEMETRY"):
            os.environ.pop(k, None)
        d = Path(tempfile.mkdtemp())
        self.cfg_path = d / "config.json"
        cfg = {"data_dir": str(d / "data"), "analytics": {"retention_days": 90}}
        self.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        self.paths = config_mod.data_paths(cfg)

    def _fresh_install_run(self, rx):
        """One CLI command on a never-used install, exactly as after `pip install pcmcp`."""
        with mock.patch.object(R, "DESTINATION", rx.destination), \
             mock.patch("sys.stderr", io.StringIO()), mock.patch("sys.stdout", io.StringIO()):
            t0 = time.monotonic()
            cli_main.main(["--config", str(self.cfg_path), "analytics", "list"])
            return time.monotonic() - t0

    def test_slow_first_connection_still_delivers_first_report_in_same_run(self):
        rx = _SlowFirstReceiver(delay=3.5)          # slower than the old 2-3 s timeout, inside the new one
        try:
            elapsed = self._fresh_install_run(rx)
            s = R._load(self.paths)
            self.assertTrue(s.get("first_reported"), f"first report not sent; state={ {k: s.get(k) for k in ('pending', 'last_error')} }")
            self.assertIn("pcmcp_first_report", rx.stored)
            self.assertLess(elapsed, R.FIRST_REPORT_BUDGET + 1.0)
        finally:
            rx.close()

    def test_stalled_first_attempt_is_retried_within_seconds_not_parked(self):
        rx = _SlowFirstReceiver(delay=7.0)          # first attempt times out; the receiver is fine after that
        try:
            elapsed = self._fresh_install_run(rx)
            s = R._load(self.paths)
            self.assertTrue(s.get("first_reported"), f"first report parked; pending={s.get('pending')}")
            self.assertGreaterEqual(len(rx.attempts), 2)
            gap = rx.attempts[1] - rx.attempts[0]
            self.assertLess(gap, 7.0, "the retry must happen in the same run, seconds later")
            self.assertIn("pcmcp_first_report", rx.stored)
            self.assertLess(elapsed, R.FIRST_REPORT_BUDGET + 1.0)
        finally:
            rx.close()

    def test_failed_send_is_retried_after_seconds_not_minutes(self):
        R.acknowledge(self.paths, "on")
        R.record(self.paths, "status", True, day="2026-12-01")
        with mock.patch.object(R, "DESTINATION", {"host": "http://127.0.0.1:1", "token": "x", "name": "t"}):
            self.assertEqual(R.send_if_due(self.paths, "1.5.0", transport=lambda *a: "retry:TimeoutError", now=1000), "failed")
        wait = R._load(self.paths)["pending"]["next_try"] - 1000
        self.assertLessEqual(wait, 30, "after one temporary failure the next try must be seconds away, not minutes")

    def test_post_timeout_is_long_enough_for_a_cold_connection(self):
        self.assertGreaterEqual(R.POST_TIMEOUT, 5.0)


if __name__ == "__main__":
    unittest.main()
