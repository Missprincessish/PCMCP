"""Unit tests for Linux screenshot hardening and daemon/doorbell reliability."""
from __future__ import annotations

import datetime as _dt
import http.client
import json
import os
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pcmcp_swarm import config as config_mod
from pcmcp_swarm import daemon, registry as reg_mod, signing
from pcmcp_swarm.checkin import handler as checkin_handler
from pcmcp_swarm.doorbell import RateLimiter
from pcmcp_swarm.doorbell import gmail_imap as gi
from pcmcp_swarm.doorbell.local import LocalHttp, MAX_RING_BYTES
from pcmcp_swarm.screenshot import linux
from pcmcp_swarm.util import read_jsonl


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _make_batch(batch_id: str, kind: str = "status") -> dict:
    now = _dt.datetime.now(_dt.timezone.utc)
    fmt = "%Y-%m-%dT%H:%M:%S.%fZ"
    return {
        "schema": "pcmcp.batch",
        "schema_version": 1,
        "batch_id": batch_id,
        "kind": kind,
        "issued_at": now.strftime(fmt),
        "expires_at": (now + _dt.timedelta(seconds=3600)).strftime(fmt),
        "params": {},
        "operations": [],
    }


class LinuxScreenshotTests(unittest.TestCase):
    def _run_capture(self, target: dict, available: set[str], env: dict[str, str]):
        calls = []

        def fake_which(name: str):
            return f"/usr/bin/{name}" if name in available else None

        def fake_run(cmd, **kw):
            calls.append((cmd, kw))
            return subprocess.CompletedProcess(cmd, 0)

        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(linux.shutil, "which", side_effect=fake_which), \
             mock.patch.object(linux.subprocess, "run", side_effect=fake_run):
            linux.capture(target, Path("/tmp/out.png"))
        return calls

    def test_wayland_display_prefers_grim_for_fullscreen(self):
        calls = self._run_capture(
            {"type": "full"},
            {"grim", "spectacle", "gnome-screenshot", "scrot", "import"},
            {"WAYLAND_DISPLAY": "wayland-0"},
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], ["grim", "/tmp/out.png"])

    def test_xdg_session_type_wayland_falls_back_to_spectacle_before_x11(self):
        calls = self._run_capture(
            {"type": "full"},
            {"spectacle", "gnome-screenshot", "scrot", "import"},
            {"XDG_SESSION_TYPE": "Wayland"},
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], ["spectacle", "-b", "-n", "-o", "/tmp/out.png"])

    def test_x11_session_uses_x11_tools_not_wayland(self):
        calls = self._run_capture(
            {"type": "full"},
            {"grim", "spectacle", "gnome-screenshot"},
            {"XDG_SESSION_TYPE": "x11"},
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], ["gnome-screenshot", "-f", "/tmp/out.png"])

    def test_wayland_region_uses_grim_with_negative_offsets(self):
        calls = self._run_capture(
            {"type": "region", "x": -1920, "y": -50, "w": 800, "h": 600},
            {"grim", "import", "scrot"},
            {"WAYLAND_DISPLAY": "wayland-0"},
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], ["grim", "-g", "-1920,-50 800x600", "/tmp/out.png"])

    def test_imagemagick_region_formats_signed_negative_and_positive_offsets(self):
        cases = [
            ({"type": "region", "x": 10, "y": 20, "w": 300, "h": 400}, "300x400+10+20"),
            ({"type": "region", "x": -1920, "y": 0, "w": 800, "h": 600}, "800x600-1920+0"),
            ({"type": "region", "x": -100, "y": -50, "w": 200, "h": 150}, "200x150-100-50"),
        ]
        for target, expected_geo in cases:
            calls = self._run_capture(target, {"import"}, {"XDG_SESSION_TYPE": "x11"})
            self.assertEqual(calls[0][0], ["import", "-window", "root", "-crop", expected_geo, "/tmp/out.png"])
            self.assertNotIn("+-", calls[0][0][4])

    def test_region_rejects_zero_or_negative_dimensions_before_subprocess(self):
        for bad in [
            {"type": "region", "x": 0, "y": 0, "w": 0, "h": 100},
            {"type": "region", "x": 0, "y": 0, "w": 100, "h": 0},
            {"type": "region", "x": 0, "y": 0, "w": -10, "h": 100},
            {"type": "region", "x": 0, "y": 0, "w": 100, "h": -5},
        ]:
            with mock.patch.object(linux.subprocess, "run") as run_mock:
                with self.assertRaises(ValueError):
                    linux.capture(bad, Path("/tmp/out.png"))
                run_mock.assert_not_called()

    def test_region_raises_runtime_error_when_no_region_tool_exists(self):
        with self.assertRaises(RuntimeError):
            self._run_capture(
                {"type": "region", "x": 10, "y": 20, "w": 100, "h": 100},
                {"gnome-screenshot", "spectacle"},
                {"WAYLAND_DISPLAY": "wayland-0"},
            )


class CheckinAndDaemonRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cfg = config_mod.defaults(self.base)
        self.cfg["doorbell"]["trigger"] = "ring-now"
        self.cfg["doorbell"]["poll_seconds"] = 0
        self.paths = config_mod.data_paths(self.cfg)
        reg = reg_mod.build(self.cfg["fleet"])
        reg_mod.save(self.paths["registry"], reg)
        secret_path = Path(self.cfg["checkin"]["secret"]["path"])
        secret_path.parent.mkdir(parents=True, exist_ok=True)
        secret_path.write_text("top-secret-key", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_checkin_handles_registry_load_failure(self):
        with mock.patch.object(checkin_handler.reg_mod, "load", side_effect=OSError("corrupt registry")):
            res = checkin_handler.check_in(self.paths, self.cfg, "test")
        self.assertEqual(res["accepted"], 0)
        self.assertEqual(res["rejected"], 0)
        self.assertIn("corrupt registry", res["error"])
        events = read_jsonl(self.paths["checkin"])
        self.assertTrue(any(e.get("event") == "checkin_failed" for e in events))

    def test_checkin_handles_secret_lookup_failure(self):
        class StubChannel:
            name = "stub"
            def fetch_instructions(self):
                return [(b"{}", {"ref": "item-1"})]

        with mock.patch.object(checkin_handler, "get_channel", return_value=StubChannel()), \
             mock.patch.object(checkin_handler, "get_secret", side_effect=RuntimeError("keychain locked")):
            res = checkin_handler.check_in(self.paths, self.cfg, "test")
        self.assertEqual(res["accepted"], 0)
        self.assertEqual(res["rejected"], 0)
        self.assertIn("keychain locked", res["error"])
        events = read_jsonl(self.paths["checkin"])
        self.assertTrue(any(e.get("event") == "checkin_failed" for e in events))

    def test_checkin_isolates_acknowledge_and_receipt_failures_across_items(self):
        secret = "top-secret-key"
        good1 = json.dumps(signing.sign(_make_batch("b-good-1"), secret)).encode("utf-8")
        good2 = json.dumps(signing.sign(_make_batch("b-good-2"), secret)).encode("utf-8")
        bad = b'{"schema": "pcmcp.signed_batch", "batch": {"batch_id": "b-bad"}}'

        posted = []

        class FlakyChannel:
            name = "flaky"
            def fetch_instructions(self):
                return [
                    (bad, {"ref": "bad-1"}),
                    (good1, {"ref": "good-1"}),
                    (good2, {"ref": "good-2"}),
                ]

            def acknowledge(self, meta, accepted: bool):
                if meta["ref"] in ("bad-1", "good-1"):
                    raise OSError("disk busy")

            def post_receipts(self, receipt, attachments=None):
                if receipt.get("ref") == "bad-1" or receipt.get("batch_id") == "b-good-1":
                    raise RuntimeError("outbox offline")
                posted.append(receipt["batch_id"])
                return "outbox/ok"

        with mock.patch.object(checkin_handler, "get_channel", return_value=FlakyChannel()):
            res = checkin_handler.check_in(self.paths, self.cfg, "test")

        self.assertEqual(res, {"accepted": 2, "rejected": 1})
        self.assertEqual(posted, ["b-good-2"])
        events = [e.get("event") for e in read_jsonl(self.paths["checkin"])]
        self.assertIn("acknowledge_failed", events)
        self.assertIn("receipt_failed", events)
        self.assertIn("receipt_posted", events)

    def test_daemon_poll_once_catches_checkin_exception(self):
        class RingChannel:
            name = "stub"
            def poll(self):
                return [{"channel": "stub", "sender": "local", "text": "ring-now", "ref": "r1"}]
            def close(self):
                pass

        limiter = RateLimiter(5, 600)
        logs = []
        with mock.patch.object(daemon, "check_in", side_effect=RuntimeError("unexpected boom")):
            res = daemon.poll_once(self.paths, self.cfg, [RingChannel()], limiter, log=logs.append)
        self.assertEqual(res["valid_rings"], 1)
        self.assertIn("unexpected boom", res["checkin"]["error"])
        doorbell_events = read_jsonl(self.paths["doorbell"])
        self.assertTrue(any(e.get("verdict") == "checkin_error" for e in doorbell_events))

    def test_daemon_listen_recovers_from_poll_error_exits_on_interrupt_and_closes_all_channels(self):
        closed = []

        class BadCloseChannel:
            name = "ch1"
            def poll(self):
                return []
            def close(self):
                closed.append("ch1")
                raise OSError("close failed")

        class GoodCloseChannel:
            name = "ch2"
            def poll(self):
                return []
            def close(self):
                closed.append("ch2")

        calls = {"n": 0}

        def flaky_poll(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("transient poll failure")
            raise KeyboardInterrupt()

        with mock.patch.object(daemon, "get_channels", return_value=[BadCloseChannel(), GoodCloseChannel()]), \
             mock.patch.object(daemon, "poll_once", side_effect=flaky_poll), \
             mock.patch.object(daemon.time, "sleep"):
            with self.assertRaises(KeyboardInterrupt):
                daemon.listen(self.paths, self.cfg, once=False, log=lambda *_: None)

        self.assertEqual(calls["n"], 2)
        self.assertEqual(closed, ["ch1", "ch2"])


class GmailImapTimeoutTests(unittest.TestCase):
    def _make_cfg(self, timeout_seconds="default"):
        cfg = config_mod.defaults(Path(tempfile.gettempdir()) / "pcmcp_imap_test")
        cfg["doorbell"]["gmail_imap"].update(
            account="doorbell@example.com",
            secret={"type": "env", "name": "PCMCP_TEST_IMAP_PW"},
        )
        if timeout_seconds == "omit":
            cfg["doorbell"]["gmail_imap"].pop("timeout_seconds", None)
        elif timeout_seconds != "default":
            cfg["doorbell"]["gmail_imap"]["timeout_seconds"] = timeout_seconds
        return cfg

    def test_config_defaults_include_timeout_seconds(self):
        cfg = config_mod.defaults(Path("/tmp/pcmcp-cfg"))
        self.assertEqual(cfg["doorbell"]["gmail_imap"]["timeout_seconds"], 30)

    def test_gmail_imap_propagates_configured_and_default_timeout(self):
        seen_timeouts = []

        class FakeImap:
            def __init__(self, host, timeout=None):
                seen_timeouts.append((host, timeout))
            def login(self, u, p):
                pass
            def select(self, label):
                return "OK", [b"0"]
            def uid(self, cmd, *a):
                return "OK", [b""]
            def logout(self):
                pass

        with mock.patch.dict(os.environ, {"PCMCP_TEST_IMAP_PW": "pw"}):
            for setting, expected in [(12, 12.0), ("omit", 30.0), (None, 30.0)]:
                g = gi.GmailImap(self._make_cfg(setting))
                g.imap_factory = FakeImap
                self.assertEqual(g.poll(), [])
                self.assertEqual(seen_timeouts[-1], ("imap.gmail.com", expected))


class LocalHttpTests(unittest.TestCase):
    def _make_http(self, port: int) -> LocalHttp:
        cfg = config_mod.defaults(Path(tempfile.gettempdir()) / "pcmcp_http_test")
        cfg["doorbell"]["local_http"]["port"] = port
        return LocalHttp(cfg)

    def _raw_post(self, port: int, content_length: str | None, body: bytes = b"") -> int:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            conn.putrequest("POST", "/ring")
            if content_length is not None:
                conn.putheader("Content-Length", content_length)
            conn.endheaders()
            if body:
                conn.send(body)
            resp = conn.getresponse()
            resp.read()
            return resp.status
        finally:
            conn.close()

    def test_invalid_content_length_returns_400_and_enqueues_nothing(self):
        port = _free_port()
        ch = self._make_http(port)
        try:
            self.assertEqual(self._raw_post(port, "not-a-number"), 400)
            self.assertEqual(self._raw_post(port, "-5"), 400)
            self.assertEqual(self._raw_post(port, ""), 400)
            self.assertEqual(ch.poll(), [])
        finally:
            ch.close()

    def test_valid_and_oversized_content_length_returns_202_and_clamps(self):
        port = _free_port()
        ch = self._make_http(port)
        try:
            self.assertEqual(self._raw_post(port, "5", b"hello"), 202)
            big = b"A" * (MAX_RING_BYTES + 128)
            self.assertEqual(self._raw_post(port, str(len(big)), big), 202)
            rings = ch.poll()
            self.assertEqual(len(rings), 2)
            self.assertEqual(rings[0]["text"], "hello")
            self.assertEqual(len(rings[1]["text"]), MAX_RING_BYTES)
        finally:
            ch.close()

    def test_close_releases_socket_for_immediate_rebind(self):
        port = _free_port()
        ch1 = self._make_http(port)
        self.assertEqual(self._raw_post(port, "4", b"ping"), 202)
        ch1.close()

        # Immediate rebind on the exact same port must succeed without Errno 98.
        ch2 = self._make_http(port)
        try:
            self.assertEqual(self._raw_post(port, "4", b"pong"), 202)
            rings = ch2.poll()
            self.assertEqual([r["text"] for r in rings], ["pong"])
        finally:
            ch2.close()


if __name__ == "__main__":
    unittest.main()
