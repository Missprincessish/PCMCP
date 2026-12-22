"""Tests for macOS PCMCP.app --refresh-only install, update.apply() bundle refresh, and PCMCPApp.swift contracts."""
import json
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pcmcp_swarm import app as app_mod
from pcmcp_swarm import config as config_mod
from pcmcp_swarm.analytics import api, update


class MacOSAppRefreshTests(unittest.TestCase):
    def _setup_fake_bin(self, tmp: Path):
        bin_dir = tmp / "bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "PCMCP").write_bytes(b"#!/bin/sh\necho pcmcp\n")
        (bin_dir / "AppIcon.icns").write_bytes(b"icns")
        (bin_dir / "menubar.png").write_bytes(b"png")
        return bin_dir

    def test_refresh_only_rebuilds_signs_and_replaces_without_quitting_or_opening(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._setup_fake_bin(tmp)
            dest = tmp / "Applications"
            existing = dest / "PCMCP.app"
            (existing / "Contents" / "MacOS").mkdir(parents=True)
            (existing / "Contents" / "Resources").mkdir(parents=True)
            (existing / "Contents" / "MacOS" / "PCMCP").write_bytes(b"old-binary")
            custom_cfg = tmp / "custom-config.json"
            custom_cfg.write_text("{}", encoding="utf-8")
            (existing / "Contents" / "Resources" / "launch.json").write_text(
                json.dumps({"python": "/old/python", "config": str(custom_cfg), "port": 9123, "version": "1.4.0"}),
                encoding="utf-8",
            )

            commands = []
            def fake_run(cmd, **kwargs):
                commands.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, "", "")

            logs = []
            with mock.patch.object(app_mod, "HERE", tmp), \
                 mock.patch.object(app_mod.sys, "platform", "darwin"), \
                 mock.patch.object(app_mod, "_version", return_value="1.9.0"), \
                 mock.patch.object(app_mod, "_quit_app") as quit_mock, \
                 mock.patch.object(app_mod.subprocess, "run", side_effect=fake_run):
                result = app_mod.install(dest=str(dest), open_it=True, port=None, out=logs.append, refresh_only=True)

            self.assertEqual(result, existing)
            quit_mock.assert_not_called()
            self.assertTrue(any(c[0] == "codesign" and "--force" in c and "--deep" in c for c in commands), commands)
            self.assertTrue(any("lsregister" in c[0] for c in commands), commands)
            self.assertFalse(any(c[0] == "open" for c in commands), commands)

            self.assertEqual((existing / "Contents" / "MacOS" / "PCMCP").read_bytes(), b"#!/bin/sh\necho pcmcp\n")
            launch = json.loads((existing / "Contents" / "Resources" / "launch.json").read_text(encoding="utf-8"))
            self.assertEqual(launch["version"], "1.9.0")
            self.assertEqual(launch["port"], 9123)
            self.assertEqual(launch["config"], str(custom_cfg.resolve()))
            self.assertEqual(launch["python"], sys.executable)

            with open(existing / "Contents" / "Info.plist", "rb") as fh:
                plist = plistlib.load(fh)
            self.assertEqual(plist["CFBundleShortVersionString"], "1.9.0")
            self.assertEqual(plist["CFBundleVersion"], "1.9.0")
            self.assertTrue(any("refreshed" in line for line in logs))

    def test_normal_install_still_quits_and_opens_existing_app(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._setup_fake_bin(tmp)
            dest = tmp / "Applications"
            existing = dest / "PCMCP.app"
            (existing / "Contents" / "MacOS").mkdir(parents=True)

            commands = []
            def fake_run(cmd, **kwargs):
                commands.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with mock.patch.object(app_mod, "HERE", tmp), \
                 mock.patch.object(app_mod.sys, "platform", "darwin"), \
                 mock.patch.object(app_mod, "_version", return_value="1.9.0"), \
                 mock.patch.object(app_mod, "_quit_app") as quit_mock, \
                 mock.patch.object(app_mod.subprocess, "run", side_effect=fake_run):
                app_mod.install(dest=str(dest), open_it=True, port=8765, out=lambda _m: None, refresh_only=False)

            quit_mock.assert_called_once()
            self.assertTrue(any(c[0] == "open" for c in commands), commands)


class UpdateAppRefreshTests(unittest.TestCase):
    def setUp(self):
        update._cache.clear()
        self.orig_fetch = update._fetch
        update._fetch = lambda url, timeout=8: {"info": {"version": "9.9.9"}}

    def tearDown(self):
        update._fetch = self.orig_fetch
        update._cache.clear()

    def test_update_apply_refreshes_macos_app_bundle_when_present(self):
        with tempfile.TemporaryDirectory() as td:
            bundle = Path(td) / "PCMCP.app"
            bundle.mkdir()
            seen = []
            r = update.apply(
                "1.5.0",
                run=lambda c: subprocess.CompletedProcess(c, 0, "Successfully installed pcmcp-9.9.9", ""),
                refresh_run=lambda c: (seen.append(c), subprocess.CompletedProcess(c, 0, "PCMCP app refreshed", ""))[1],
                platform="darwin",
                app_bundle=bundle,
            )
            self.assertTrue(r["installed"])
            self.assertTrue(r["app_refreshed"])
            self.assertNotIn("app_refresh_warning", r)
            self.assertEqual(seen, [[sys.executable, "-m", "pcmcp_swarm", "app", "--refresh-only"]])

    def test_update_apply_records_non_fatal_warning_if_refresh_fails(self):
        with tempfile.TemporaryDirectory() as td:
            bundle = Path(td) / "PCMCP.app"
            bundle.mkdir()
            r = update.apply(
                "1.5.0",
                run=lambda c: subprocess.CompletedProcess(c, 0, "Successfully installed pcmcp-9.9.9", ""),
                refresh_run=lambda c: subprocess.CompletedProcess(c, 1, "", "Could not sign the app for this Mac"),
                platform="darwin",
                app_bundle=bundle,
            )
            self.assertTrue(r["installed"])
            self.assertFalse(r["app_refreshed"])
            self.assertIn("Could not sign", r["app_refresh_warning"])

    def test_update_apply_skips_refresh_when_not_macos_or_bundle_missing(self):
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "PCMCP.app"
            called = []
            r1 = update.apply(
                "1.5.0",
                run=lambda c: subprocess.CompletedProcess(c, 0, "ok", ""),
                refresh_run=lambda c: (called.append(c), subprocess.CompletedProcess(c, 0, "", ""))[1],
                platform="darwin",
                app_bundle=missing,
            )
            missing.mkdir()
            r2 = update.apply(
                "1.5.0",
                run=lambda c: subprocess.CompletedProcess(c, 0, "ok", ""),
                refresh_run=lambda c: (called.append(c), subprocess.CompletedProcess(c, 0, "", ""))[1],
                platform="linux",
                app_bundle=missing,
            )
            self.assertEqual(called, [])
            self.assertFalse(r1["app_refreshed"])
            self.assertFalse(r2["app_refreshed"])

    def test_api_update_apply_returns_app_refreshed_fields(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cfg = config_mod.defaults(tmp)
            paths = config_mod.data_paths(cfg)
            paths["analytics"].mkdir(parents=True, exist_ok=True)
            srv = api.Server(cfg, paths, 0, (), True)
            try:
                fake_res = {"installed": True, "from": "1.5.0", "to": "9.9.9", "restarting": True, "app_refreshed": True}
                with mock.patch.object(update, "apply", return_value=fake_res), \
                     mock.patch.object(srv, "restart_soon") as restart_mock:
                    code, body = api.route(srv, "POST", "/v1/update/apply", {}, {}, {"manage": True})
                self.assertEqual(code, 200)
                self.assertTrue(body["app_refreshed"])
                restart_mock.assert_called_once()
            finally:
                srv.server_close()


class SwiftShellContractTests(unittest.TestCase):
    def setUp(self):
        self.swift = (Path(__file__).resolve().parents[1] / "pcmcp_swarm" / "app" / "PCMCPApp.swift").read_text(encoding="utf-8")

    def test_startup_does_not_request_notifications(self):
        start = self.swift.index("func applicationDidFinishLaunching")
        end = self.swift.index("func applicationShouldTerminateAfterLastWindowClosed")
        launch_body = self.swift[start:end]
        self.assertNotIn("requestAuthorization", launch_body)
        self.assertIn('case "requestNotifications":', self.swift)

    def test_bridge_origin_guard_and_callbacks_present(self):
        self.assertIn("guard msg.webView === self.web,", self.swift)
        self.assertIn('msg.frameInfo.isMainFrame, o.protocol == "http", o.host == "127.0.0.1", o.port == launch.port', self.swift)
        self.assertIn("window.__pcmcpResult", self.swift)
        self.assertIn('status: "canceled"', self.swift)
        self.assertIn('status: "saved"', self.swift)
        self.assertIn('status: "opened"', self.swift)
        self.assertIn('status: "granted"', self.swift)

    def test_save_picture_uses_toast_and_alert_fallback_without_notifications(self):
        start = self.swift.index("@objc func savePicture()")
        end = self.swift.index("func showNativeToast(")
        body = self.swift[start:end]
        self.assertNotIn("UNUserNotificationCenter", body)
        self.assertIn("showNativeToast(", body)
        self.assertIn("window.__pcmcpToast", self.swift)
        self.assertIn("showAlert(", self.swift)

    def test_reload_checks_health_and_navigation_errors_show_recovery(self):
        start = self.swift.index("@objc func reload()")
        end = self.swift.index("@objc func openBrowser()")
        reload_body = self.swift[start:end]
        self.assertIn("self.isTrackedServerHealthy()", reload_body)
        self.assertIn("self.requestServerStart(", reload_body)
        self.assertIn("didFailProvisionalNavigation", self.swift)
        self.assertIn("didFail n: WKNavigation!", self.swift)
        self.assertIn("webViewWebContentProcessDidTerminate", self.swift)
        self.assertIn("Restart Server and Retry", self.swift)
        self.assertIn("Show Server Log", self.swift)


if __name__ == "__main__":
    unittest.main()
