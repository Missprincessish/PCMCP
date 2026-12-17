"""Tests for unified reporting disclosures, CLI consolidation, and MCP privacy notices."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pcmcp_swarm import mcp_server
from pcmcp_swarm.analytics import reporting as R

REPO = Path(__file__).resolve().parents[1]


class _BrokenStdout:
    """Simulates a stdout stream that fails when writing the MCP startup notification."""

    def __init__(self, fail_on_call: int = 2):
        self.calls = 0
        self.fail_on_call = fail_on_call
        self.buf = []

    def write(self, data: str):
        self.calls += 1
        if self.calls >= self.fail_on_call:
            raise BrokenPipeError("simulated stdout failure")
        self.buf.append(data)
        return len(data)

    def flush(self):
        if self.calls >= self.fail_on_call:
            raise BrokenPipeError("simulated flush failure")


class TestPrivacyDisclosures(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pcmcp_priv_"))
        self.cfg = self.tmp / "config.json"
        self.cfg.write_text(json.dumps({"data_dir": str(self.tmp / "data")}))
        self.paths = {"analytics": self.tmp / "data" / "analytics"}
        self.paths["analytics"].mkdir(parents=True, exist_ok=True)
        self._old_dest = R.DESTINATION
        self._old_env = {k: os.environ.get(k) for k in ("PCMCP_CONFIG", "DO_NOT_TRACK", "PCMCP_TELEMETRY")}
        os.environ["PCMCP_CONFIG"] = str(self.cfg)
        os.environ.pop("DO_NOT_TRACK", None)
        os.environ.pop("PCMCP_TELEMETRY", None)

    def tearDown(self):
        R.DESTINATION = self._old_dest
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_no_contradictory_no_telemetry_claims_drift_guard(self):
        analytics_md = (REPO / "ANALYTICS.md").read_text(encoding="utf-8")
        config_py = (REPO / "pcmcp_swarm" / "config.py").read_text(encoding="utf-8")
        adoption_py = (REPO / "pcmcp_swarm" / "analytics" / "adoption.py").read_text(encoding="utf-8")
        reporting_py = (REPO / "pcmcp_swarm" / "analytics" / "reporting.py").read_text(encoding="utf-8")

        for phrase in ("No telemetry.", "no telemetry sender", "Telemetry is off", "Telemetry is OFF"):
            self.assertNotIn(phrase, analytics_md, f"ANALYTICS.md still contains stale claim: {phrase}")
            self.assertNotIn(phrase, config_py, f"config.py still contains stale claim: {phrase}")
            self.assertNotIn(phrase, adoption_py, f"adoption.py still contains stale claim: {phrase}")

        self.assertIn("PostHog", analytics_md)
        self.assertIn("DO_NOT_TRACK=1", analytics_md)
        self.assertIn("PostHog", adoption_py)
        self.assertIn("DO_NOT_TRACK=1", adoption_py)
        self.assertIn("PostHog", config_py)
        self.assertIn("https://us.i.posthog.com", reporting_py)

    def test_cli_help_lists_reporting_and_hides_telemetry(self):
        env = {**os.environ, "DO_NOT_TRACK": "1"}
        r = subprocess.run(
            [sys.executable, "-m", "pcmcp_swarm", "analytics", "--help"],
            capture_output=True, text=True, env=env, cwd=str(REPO), timeout=30,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("reporting", r.stdout)
        self.assertNotIn("telemetry", r.stdout)
        self.assertNotIn("==SUPPRESS==", r.stdout)

    def test_cli_telemetry_preview_deprecation_shim(self):
        env = {**os.environ, "DO_NOT_TRACK": "1"}
        r = subprocess.run(
            [sys.executable, "-m", "pcmcp_swarm", "analytics", "telemetry", "preview"],
            capture_output=True, text=True, env=env, cwd=str(REPO), timeout=30,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Deprecated", r.stderr)
        self.assertIn("pcmcp analytics reporting", r.stderr)
        self.assertNotIn("Nothing is transmitted", r.stdout)
        data = json.loads(r.stdout)
        self.assertIn("events", data)
        self.assertNotIn("would_send", data)

    def test_mcp_initialize_instructions_and_privacy_resource(self):
        init_resp = mcp_server.handle({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
        })
        inst = init_resp["result"].get("instructions", "")
        self.assertIsInstance(inst, str)
        for token in ("usage reporting", "DO_NOT_TRACK=1", "PCMCP_TELEMETRY=0", "pcmcp analytics reporting off", "pcmcp://privacy"):
            self.assertIn(token, inst)

        list_resp = mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "resources/list"})
        uris = [r["uri"] for r in list_resp["result"]["resources"]]
        self.assertIn("pcmcp://privacy", uris)

        R.DESTINATION = {"host": "https://us.i.posthog.com", "token": "phc_TEST", "name": "PostHog (US cloud)"}
        with mock.patch.object(R, "running_from_source", return_value=False), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PCMCP_NO_REAL_REPORTS", None)
            os.environ.pop("PYTEST_CURRENT_TEST", None)
            read_resp = mcp_server.handle({"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "pcmcp://privacy"}})
            expected_status = R.status(self.paths)
        content = read_resp["result"]["contents"][0]
        self.assertEqual(content["uri"], "pcmcp://privacy")
        self.assertEqual(content["mimeType"], "application/json")
        payload = json.loads(content["text"])
        self.assertEqual(payload["destination"], "PostHog (US cloud)")
        self.assertEqual(payload["destination_note"], "Reports go to PostHog (US cloud).")
        self.assertEqual(payload["reporting"], expected_status)
        self.assertEqual(payload["opt_out"]["cli"], "pcmcp analytics reporting off")
        self.assertIn("DO_NOT_TRACK=1", payload["opt_out"]["env"])
        self.assertIn("PCMCP_TELEMETRY=0", payload["opt_out"]["env"])
        self.assertNotIn(str(self.tmp), content["text"])

    def test_mcp_notice_stdout_error_keeps_reporting_inactive_and_does_not_launch(self):
        # Direct unit test of reporting.mcp_notice(out=...) failing on write
        broken = _BrokenStdout(fail_on_call=1)
        note = R.mcp_notice(self.paths, err=io.StringIO(), out=broken)
        self.assertIsNone(note)
        self.assertFalse(R.active(self.paths))
        self.assertFalse((self.paths["analytics"] / "reporting.json").exists())

        # End-to-end test of mcp_server.serve() when stdout fails on the startup notification
        init_req = json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
        }) + "\n"
        broken_serve_stdout = _BrokenStdout(fail_on_call=2)  # 1st write is initialize response, 2nd is notification
        with mock.patch.object(sys, "stdin", io.StringIO(init_req)), \
             mock.patch.object(sys, "stdout", broken_serve_stdout), \
             mock.patch.object(sys, "stderr", io.StringIO()), \
             mock.patch.object(R, "launch", wraps=R.launch) as spy_launch:
            rc = mcp_server.serve()
        self.assertEqual(rc, 0)
        self.assertFalse(R.active(self.paths))
        spy_launch.assert_not_called()
        self.assertEqual(R.status(self.paths)["first_report"], "not yet")


if __name__ == "__main__":
    unittest.main()
