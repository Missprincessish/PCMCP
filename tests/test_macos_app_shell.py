"""Contract and lifecycle tests for the macOS app shell (pcmcp_swarm/app/PCMCPApp.swift)."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from pcmcp_swarm import config
from pcmcp_swarm.analytics import api, connectors

ROOT = Path(__file__).resolve().parents[1]
SWIFT_SRC = ROOT / "pcmcp_swarm" / "app" / "PCMCPApp.swift"
BUILD_SH = ROOT / "pcmcp_swarm" / "app" / "build.sh"
UNIVERSAL_BIN = ROOT / "pcmcp_swarm" / "app" / "bin" / "PCMCP"


def _extract_method(source: str, signature_prefix: str) -> str:
    idx = source.find(signature_prefix)
    if idx < 0:
        raise AssertionError(f"Method not found: {signature_prefix}")
    brace_start = source.find("{", idx)
    depth = 0
    for i in range(brace_start, len(source)):
        ch = source[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[idx:i + 1]
    raise AssertionError(f"Unbalanced braces in method: {signature_prefix}")


class MacOSAppSwiftContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = SWIFT_SRC.read_text(encoding="utf-8")

    def test_zero_third_party_imports(self):
        imports = re.findall(r"^import\s+(\w+)", self.src, flags=re.MULTILINE)
        self.assertEqual(set(imports), {"Cocoa", "WebKit", "UserNotifications"})

    def test_create_web_view_opens_child_window_for_secret_and_approve_only(self):
        body = _extract_method(
            self.src,
            "func webView(_ w: WKWebView, createWebViewWith c: WKWebViewConfiguration",
        )
        self.assertIn("if !isOurs(u) { handOff(u); return nil }", body)
        self.assertIn('u.path == "/secret" || u.path == "/approve"', body)
        self.assertIn("WKWebView(", body)
        self.assertIn("configuration: c", body)
        self.assertIn("NSWindow(", body)
        self.assertIn("childWindows.append(", body)
        self.assertIn("return popupWeb", body)

    def test_child_window_close_and_dock_activation_policy_guard(self):
        close_cb = _extract_method(self.src, "func webViewDidClose(_ w: WKWebView)")
        self.assertIn("guard w !== self.web else { return }", close_cb)
        self.assertIn(".close()", close_cb)

        win_close = _extract_method(self.src, "func windowWillClose(_ n: Notification)")
        self.assertIn("if closing === window", win_close)
        self.assertIn("NSApp.setActivationPolicy(.accessory)", win_close)
        self.assertIn("childWindows.removeAll", win_close)
        # Ensure .accessory is only inside the main-window branch
        else_idx = win_close.index("} else {")
        acc_idx = win_close.index("NSApp.setActivationPolicy(.accessory)")
        self.assertLess(acc_idx, else_idx)

    def test_bridge_restricted_to_main_web_view(self):
        bridge = _extract_method(
            self.src,
            "func userContentController(_ c: WKUserContentController, didReceive msg: WKScriptMessage)",
        )
        self.assertIn("msg.webView === self.web", bridge)
        self.assertIn("msg.frameInfo.isMainFrame", bridge)
        self.assertIn('o.protocol == "http"', bridge)
        self.assertIn('o.host == "127.0.0.1"', bridge)
        self.assertIn("o.port == launch.port", bridge)

    def test_server_lifecycle_serialized_with_inflight_guard_and_bounded_restarts(self):
        self.assertIn('let serverQueue = DispatchQueue(label: "io.pcmcp.app.server")', self.src)
        self.assertIn("var isStartingServer = false", self.src)
        self.assertIn("var restartCount = 0", self.src)
        self.assertIn("let maxAutoRestarts =", self.src)

        req_start = _extract_method(self.src, "func requestServerStart(")
        self.assertIn("if isStartingServer", req_start)
        self.assertIn("serverQueue.async", req_start)

        recovery = _extract_method(self.src, "func scheduleAutoRecovery(")
        self.assertIn("nextCount <= maxAutoRestarts", recovery)
        self.assertIn("serverQueue.async", recovery)

    def test_termination_handler_attached_before_run_and_timeout_cleans_up_process(self):
        ensure = _extract_method(self.src, "func ensureServer(")
        handler_idx = ensure.index("p.terminationHandler =")
        run_idx = ensure.index("try p.run()")
        self.assertLess(handler_idx, run_idx, "terminationHandler must be attached before try p.run()")
        self.assertIn("terminateProcess(p)", ensure)
        self.assertIn("if server === p { server = nil }", ensure)

        on_exit = _extract_method(self.src, "func handleServerExit(_ proc: Process)")
        self.assertIn("guard self.server === proc else { return }", on_exit)
        self.assertIn("self.server = nil", on_exit)
        self.assertIn('self.token = ""', on_exit)
        self.assertIn("if self.isAppTerminating() { return }", on_exit)
        self.assertIn("scheduleAutoRecovery(", on_exit)

    def test_did_fail_provisional_navigation_and_reload_health_check(self):
        nav_fail = _extract_method(
            self.src,
            "func webView(_ w: WKWebView, didFailProvisionalNavigation",
        )
        self.assertIn("guard w === self.web else { return }", nav_fail)
        self.assertIn("NSURLErrorCancelled", nav_fail)
        self.assertIn("isTrackedServerHealthy()", nav_fail)
        self.assertIn("scheduleAutoRecovery(", nav_fail)

        reload_fn = _extract_method(self.src, "@objc func reload()")
        self.assertIn("isTrackedServerHealthy()", reload_fn)
        self.assertIn("requestServerStart(", reload_fn)

        healthy_fn = _extract_method(self.src, "func isTrackedServerHealthy() -> Bool")
        self.assertIn("health()", healthy_fn)
        self.assertIn("portOwner() == expectedPid", healthy_fn)
        self.assertIn("reusedPid", healthy_fn)

    def test_application_will_terminate_scoped_to_owned_or_adopted_process(self):
        term = _extract_method(self.src, "func applicationWillTerminate(_ n: Notification)")
        self.assertIn("isTerminating = true", term)
        self.assertIn("terminateProcess(p)", term)
        self.assertIn("kill(reusedPid, SIGTERM)", term)


class PopupEndpointsContractTests(unittest.TestCase):
    """Verify the local /secret and /approve endpoints expected by PCMCP.app child windows."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        cfg = config.load(str(root / "config.json"))
        cfg["data_dir"] = str(root / "data")
        self.paths = config.data_paths(cfg)
        self.srv = api.Server(cfg, self.paths, port=0, allow_manage=True)
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()
        self.origin = f"http://127.0.0.1:{self.srv.port}"
        self.token = self.srv.mint_session(self.origin, True)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self._tmp.cleanup()

    def _api_json(self, method: str, path: str, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Origin": self.origin,
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = Request(self.origin + path, data=data, headers=headers, method=method)
        with urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_secret_popup_flow_returns_200_for_key_connector(self):
        key_types = [
            c.type_id for c in connectors.all_types()
            if c.auth in ("token", "api_key") and c.type_id != "mcp"
        ]
        self.assertEqual(len(key_types), 14)

        # Verify end-to-end /secret-link -> GET /secret -> POST /secret with same-origin headers
        status, conn = self._api_json(
            "POST",
            "/v1/connections",
            {"type": "github", "label": "Test GH", "params": {"repo": "octocat/hello-world"}},
        )
        self.assertEqual(status, 201)
        status, link = self._api_json("POST", f"/v1/connections/{conn['id']}/secret-link", {})
        self.assertEqual(status, 200)
        parsed = urlparse(link["url"])
        self.assertEqual(parsed.scheme, "http")
        self.assertEqual(parsed.hostname, "127.0.0.1")
        self.assertEqual(parsed.port, self.srv.port)
        self.assertEqual(parsed.path, "/secret")

        with urlopen(link["url"], timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            html = resp.read().decode("utf-8")
        m = re.search(r'name=t value=([A-Za-z0-9_-]+)', html)
        self.assertIsNotNone(m)

        form = urlencode({"t": m.group(1), "k": "ghp_test_token_1234567890"}).encode("utf-8")
        post_req = Request(
            f"{self.origin}/secret",
            data=form,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": self.origin,
                "Sec-Fetch-Site": "same-origin",
            },
            method="POST",
        )
        with urlopen(post_req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("Saved", resp.read().decode("utf-8"))

    def test_approve_popup_flow_posts_message_and_closes(self):
        url = f"{self.origin}/approve?origin={self.origin}&state=teststate123"
        with urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            html = resp.read().decode("utf-8")
        m = re.search(r'name=t value=([A-Za-z0-9_-]+)', html)
        self.assertIsNotNone(m)

        form = urlencode({"t": m.group(1), "a": "allow", "manage": "on"}).encode("utf-8")
        post_req = Request(
            f"{self.origin}/approve",
            data=form,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": self.origin,
                "Sec-Fetch-Site": "same-origin",
            },
            method="POST",
        )
        with urlopen(post_req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            body = resp.read().decode("utf-8")
            self.assertIn("window.opener.postMessage", body)
            self.assertIn("window.close()", body)


class MacOSUniversalBuildTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "Universal Mach-O build requires macOS Xcode tools")
    def test_build_script_produces_universal_binary(self):
        proc = subprocess.run(["sh", str(BUILD_SH)], check=False, capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
        info = subprocess.run(["lipo", "-info", str(UNIVERSAL_BIN)], check=False, capture_output=True, text=True, timeout=15)
        self.assertEqual(info.returncode, 0, msg=info.stderr)
        self.assertIn("arm64", info.stdout)
        self.assertIn("x86_64", info.stdout)


if __name__ == "__main__":
    unittest.main()
