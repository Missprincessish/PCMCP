"""Regression tests for analytics boundary validation, batch fault isolation, and MCP subprocess reaping."""
from __future__ import annotations

import http.server
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock

from pcmcp_swarm import config as config_mod
from pcmcp_swarm.analytics.connectors import ConnectorError
from pcmcp_swarm.analytics.connectors._http import get_json, post_json
from pcmcp_swarm.analytics.connectors.github import GitHub
from pcmcp_swarm.analytics.connectors.mcp_client import McpServer, _Rpc
from pcmcp_swarm.analytics.connectors.pypi import PyPI
from pcmcp_swarm.analytics.engine import Engine


def _start_http_server(routes: dict[str, tuple[int, bytes]]):
    class Handler(http.server.BaseHTTPRequestHandler):
        def _serve(self):
            code, body = routes.get(self.path, (404, b'{"error": "not found"}'))
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._serve()

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length:
                self.rfile.read(length)
            self._serve()

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


def _mcp_conn(script: str, tool: str = "stats", mappings: list | None = None, allow_unannotated: bool = False) -> dict:
    return {
        "id": "mcp-test",
        "type": "mcp",
        "params": {
            "argv": [sys.executable, "-u", "-c", script],
            "tool": tool,
            "mappings": mappings or [{"metric": "mcp.total", "path": "total"}],
            "allow_unannotated": allow_unannotated,
        },
    }


class TestHttpJsonValidation(unittest.TestCase):
    def test_get_json_and_post_json_reject_non_object_by_default(self):
        routes = {
            "/list": (200, b"[]"),
            "/str": (200, b'"text"'),
            "/int": (200, b"123"),
            "/null": (200, b"null"),
            "/obj": (200, b'{"ok": true}'),
        }
        srv, base = _start_http_server(routes)
        try:
            for path in ("/list", "/str", "/int", "/null"):
                with self.subTest(method="GET", path=path):
                    with self.assertRaises(ConnectorError) as ctx:
                        get_json(base + path)
                    self.assertIn("expected dict", str(ctx.exception))
                with self.subTest(method="POST", path=path):
                    with self.assertRaises(ConnectorError) as ctx:
                        post_json(base + path, {"k": "v"})
                    self.assertIn("expected dict", str(ctx.exception))
            self.assertEqual(get_json(base + "/obj"), {"ok": True})
            self.assertEqual(post_json(base + "/obj", {"k": "v"}), {"ok": True})
            self.assertEqual(get_json(base + "/list", expect=list), [])
            self.assertEqual(post_json(base + "/list", {"k": "v"}, expect=list), [])
            with self.assertRaises(ConnectorError):
                get_json(base + "/obj", expect=list)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_github_releases_array_and_malformed_payload_guards(self):
        routes = {
            "/repos/octo/demo": (200, json.dumps({
                "stargazers_count": 42,
                "forks_count": 7,
                "open_issues_count": 3,
                "subscribers_count": 9,
            }).encode()),
            "/repos/octo/demo/releases?per_page=100&page=1": (200, json.dumps([
                {"draft": False, "assets": [{"download_count": 10}, {"download_count": 5}]},
                {"draft": True, "assets": [{"download_count": 99}]},
                {"draft": False, "assets": "not-a-list"},
            ]).encode()),
            "/repos/octo/bad-repo": (200, b"[]"),
            "/repos/octo/bad-traffic-list/traffic/clones": (200, b'{"clones": "nope"}'),
            "/repos/octo/bad-traffic-row/traffic/clones": (200, b'{"clones": ["not-a-dict"]}'),
        }
        srv, base = _start_http_server(routes)
        try:
            gh = GitHub()
            ok_conn = {"id": "gh-ok", "type": "github", "params": {"repo": "octo/demo", "api_base": base}}
            samples = gh.collect(ok_conn, ["github.stars", "github.releases", "github.release_asset_downloads"], {})
            got = {s["metric"]: s["value"] for s in samples}
            self.assertEqual(got, {"github.stars": 42.0, "github.releases": 2.0, "github.release_asset_downloads": 15.0})

            bad_repo = {"id": "gh-bad", "type": "github", "params": {"repo": "octo/bad-repo", "api_base": base}}
            with self.assertRaises(ConnectorError):
                gh.collect(bad_repo, ["github.stars"], {})

            bad_tlist = {"id": "gh-tl", "type": "github", "params": {"repo": "octo/bad-traffic-list", "api_base": base}}
            with self.assertRaises(ConnectorError):
                gh.collect(bad_tlist, ["github.traffic_clones_daily"], {"secret": "tok"})

            bad_trow = {"id": "gh-tr", "type": "github", "params": {"repo": "octo/bad-traffic-row", "api_base": base}}
            with self.assertRaises(ConnectorError):
                gh.collect(bad_trow, ["github.traffic_clones_daily"], {"secret": "tok"})
        finally:
            srv.shutdown()
            srv.server_close()

    def test_pypi_malformed_payload_guards(self):
        routes = {
            "/api/packages/bad-top/overall?mirrors=true": (200, b"[]"),
            "/api/packages/bad-data/overall?mirrors=true": (200, b'{"data": null}'),
            "/api/packages/bad-row/overall?mirrors=true": (200, b'{"data": ["not-a-dict"]}'),
        }
        srv, base = _start_http_server(routes)
        try:
            pp = PyPI()
            for pkg in ("bad-top", "bad-data", "bad-row"):
                with self.subTest(pkg=pkg):
                    conn = {"id": f"pp-{pkg}", "type": "pypi", "params": {"package": pkg, "api_base": base}}
                    with self.assertRaises(ConnectorError):
                        pp.collect(conn, ["pypi.downloads_daily_with_mirrors"], {})
        finally:
            srv.shutdown()
            srv.server_close()


class TestMcpValidationAndReaping(unittest.TestCase):
    def test_non_dict_jsonrpc_frames_raise_connector_error(self):
        for payload in ("[]", '"hello"', "123", "null"):
            with self.subTest(payload=payload):
                script = (
                    "import sys\n"
                    "sys.stdin.readline()\n"
                    f"print({payload!r}, flush=True)\n"
                )
                with self.assertRaises(ConnectorError):
                    McpServer().collect(_mcp_conn(script), ["mcp.total"], {})

    def test_non_dict_error_and_non_dict_result_raise_connector_error(self):
        err_script = (
            "import json, sys\n"
            "req = json.loads(sys.stdin.readline())\n"
            "print(json.dumps({'jsonrpc': '2.0', 'id': req['id'], 'error': 'plain-error'}), flush=True)\n"
        )
        with self.assertRaises(ConnectorError) as ctx:
            McpServer().collect(_mcp_conn(err_script), ["mcp.total"], {})
        self.assertIn("plain-error", str(ctx.exception))

        res_script = (
            "import json, sys\n"
            "req = json.loads(sys.stdin.readline())\n"
            "print(json.dumps({'jsonrpc': '2.0', 'id': req['id'], 'result': ['bad']}), flush=True)\n"
        )
        with self.assertRaises(ConnectorError):
            McpServer().collect(_mcp_conn(res_script), ["mcp.total"], {})

    def test_malformed_tools_annotations_and_content_raise_connector_error(self):
        def make_server_script(tools_res, call_res=None):
            return (
                "import json, sys\n"
                f"TOOLS_RES = {tools_res!r}\n"
                f"CALL_RES = {call_res!r}\n"
                "for line in sys.stdin:\n"
                "    m = json.loads(line)\n"
                "    if 'id' not in m:\n"
                "        continue\n"
                "    meth = m.get('method')\n"
                "    if meth == 'initialize':\n"
                "        out = {'protocolVersion': '2025-06-18', 'capabilities': {}}\n"
                "    elif meth == 'tools/list':\n"
                "        out = TOOLS_RES\n"
                "    elif meth == 'tools/call':\n"
                "        out = CALL_RES\n"
                "    else:\n"
                "        out = {}\n"
                "    print(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': out}), flush=True)\n"
            )

        valid_tools = {"tools": [{"name": "stats", "annotations": {"readOnlyHint": True}}]}
        cases = [
            ("tools_not_list", {"tools": "nope"}, None),
            ("tools_entry_not_dict", {"tools": ["nope"]}, None),
            ("annotations_not_dict", {"tools": [{"name": "stats", "annotations": "nope"}]}, None),
            ("missing_readonly_hint", {"tools": [{"name": "stats", "annotations": {}}]}, None),
            ("content_not_list", valid_tools, {"content": "nope"}),
            ("content_entry_not_dict", valid_tools, {"content": ["nope"]}),
            ("content_text_not_str", valid_tools, {"content": [{"type": "text", "text": 123}]}),
        ]
        for name, tools_res, call_res in cases:
            with self.subTest(case=name):
                script = make_server_script(tools_res, call_res)
                with self.assertRaises(ConnectorError):
                    McpServer().collect(_mcp_conn(script), ["mcp.total"], {})

    def test_rpc_close_reaps_child_ignoring_sigterm_and_closes_pipes(self):
        script = (
            "import signal, sys, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "print('{\"ready\": true}', flush=True)\n"
            "while True:\n"
            "    time.sleep(1)\n"
        )
        rpc = _Rpc([sys.executable, "-u", "-c", script], dict(os.environ))
        try:
            ready = rpc.q.get(timeout=5)
            self.assertEqual(ready, {"ready": True})
        finally:
            rpc.close()

        self.assertIsNotNone(rpc.p.poll(), "child process must be reaped after close()")
        self.assertTrue(rpc.p.stdin.closed, "stdin pipe must be closed")
        self.assertTrue(rpc.p.stdout.closed, "stdout pipe must be closed")
        if rpc.p.stderr is not None:
            self.assertTrue(rpc.p.stderr.closed, "stderr pipe must be closed")
        proc_stat = Path(f"/proc/{rpc.p.pid}/stat")
        if proc_stat.exists():
            stat_text = proc_stat.read_text(encoding="utf-8", errors="replace")
            # State is the single character after the closing ')' of the comm field.
            state = stat_text.rsplit(")", 1)[-1].strip().split()[0]
            self.assertNotEqual(state, "Z", f"child process {rpc.p.pid} remained a zombie")


class TestEngineBatchIsolation(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "data").mkdir()
        self.cfg = {"data_dir": str(self.tmp / "data"), "analytics": {"retention_days": 90}}
        self.paths = config_mod.data_paths(self.cfg)
        self.paths["analytics"].mkdir(parents=True, exist_ok=True)
        self.eng = Engine(self.cfg, self.paths)

    def tearDown(self):
        self.eng.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_batch_isolation_github_broken_mcp_and_pypi(self):
        routes = {
            "/repos/octo/demo": (200, json.dumps({"stargazers_count": 12}).encode()),
            "/repos/octo/demo/releases?per_page=100&page=1": (200, json.dumps([
                {"draft": False, "assets": [{"download_count": 4}]},
            ]).encode()),
            "/api/packages/demo-pkg/overall?mirrors=true": (200, json.dumps({
                "data": [{"category": "with_mirrors", "date": "2026-12-01", "downloads": 77}],
            }).encode()),
        }
        srv, base = _start_http_server(routes)
        try:
            gh_c = self.eng.add(
                "github", "demo", {"repo": "octo/demo", "api_base": base},
                metrics=["github.stars", "github.releases", "github.release_asset_downloads"],
            )
            broken_mcp_script = "import sys; sys.stdin.readline(); print('[]', flush=True)"
            mcp_c = self.eng.add(
                "mcp", "broken", {
                    "argv": [sys.executable, "-u", "-c", broken_mcp_script],
                    "tool": "stats",
                    "mappings": [{"metric": "mcp.total", "path": "total"}],
                },
                metrics=["mcp.total"],
            )
            pp_c = self.eng.add(
                "pypi", "demo-pkg", {"package": "demo-pkg", "api_base": base},
                metrics=["pypi.downloads_daily_with_mirrors"],
            )

            results = self.eng.collect()
            by_id = {r["connection"]: r for r in results}
            self.assertEqual(by_id[gh_c["id"]]["status"], "ok")
            self.assertEqual(by_id[gh_c["id"]]["samples"], 3)
            self.assertEqual(by_id[mcp_c["id"]]["status"], "error")
            self.assertEqual(by_id[pp_c["id"]]["status"], "ok")
            self.assertEqual(by_id[pp_c["id"]]["samples"], 1)

            # Persisted metadata in connections.json
            saved = json.loads(self.eng.cfile.read_text(encoding="utf-8"))["connections"]
            self.assertEqual(saved[gh_c["id"]]["last_status"], "ok")
            self.assertIsNotNone(saved[gh_c["id"]]["last_collected"])
            self.assertEqual(saved[pp_c["id"]]["last_status"], "ok")
            self.assertIsNotNone(saved[pp_c["id"]]["last_collected"])
            self.assertTrue(saved[mcp_c["id"]]["last_status"].startswith("error:"))

            # Stored samples for healthy connections
            latest = self.eng.store.latest()
            latest_cids = {row["connection"] for row in latest}
            self.assertIn(gh_c["id"], latest_cids)
            self.assertIn(pp_c["id"], latest_cids)
            self.assertNotIn(mcp_c["id"], latest_cids)

            # Exactly one source_inaccessible receipt for broken MCP and source_status='inaccessible'
            receipts = [
                json.loads(line)
                for line in (self.paths["analytics"] / "receipts.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            inaccessible = [r for r in receipts if r.get("kind") == "source_inaccessible"]
            self.assertEqual(len(inaccessible), 1)
            self.assertEqual(inaccessible[0]["source"], mcp_c["id"])
            row = self.eng.core.db.execute(
                "SELECT status FROM source_status WHERE source=?", (mcp_c["id"],)
            ).fetchone()
            self.assertEqual(row, ("inaccessible",))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_unexpected_exception_isolated_and_secrets_redacted(self):
        routes = {
            "/api/packages/good-pkg/overall?mirrors=true": (200, json.dumps({
                "data": [{"category": "with_mirrors", "date": "2026-12-01", "downloads": 5}],
            }).encode()),
        }
        srv, base = _start_http_server(routes)
        try:
            sec_file = self.tmp / "sec.txt"
            sec_file.write_text("TOPSECRET_PRIMARY", encoding="utf-8")
            env_file = self.tmp / "env.txt"
            env_file.write_text("TOPSECRET_ENV", encoding="utf-8")

            c1 = self.eng.add(
                "github", "boom", {"repo": "octo/boom", "api_base": base},
                secret={"type": "file", "path": str(sec_file)},
                env_secrets={"EXTRA": {"type": "file", "path": str(env_file)}},
                metrics=["github.stars"],
            )
            c2 = self.eng.add(
                "pypi", "good-pkg", {"package": "good-pkg", "api_base": base},
                metrics=["pypi.downloads_daily_with_mirrors"],
            )

            with mock.patch.object(
                GitHub, "collect", side_effect=AttributeError("leaked TOPSECRET_PRIMARY and TOPSECRET_ENV")
            ):
                results = self.eng.collect()

            by_id = {r["connection"]: r for r in results}
            self.assertEqual(by_id[c1["id"]]["status"], "error")
            self.assertNotIn("TOPSECRET_PRIMARY", by_id[c1["id"]]["detail"])
            self.assertNotIn("TOPSECRET_ENV", by_id[c1["id"]]["detail"])
            self.assertIn("***", by_id[c1["id"]]["detail"])
            self.assertEqual(by_id[c2["id"]]["status"], "ok")

            saved_text = self.eng.cfile.read_text(encoding="utf-8")
            self.assertNotIn("TOPSECRET_PRIMARY", saved_text)
            self.assertNotIn("TOPSECRET_ENV", saved_text)
            receipts_text = (self.paths["analytics"] / "receipts.jsonl").read_text(encoding="utf-8")
            self.assertNotIn("TOPSECRET_PRIMARY", receipts_text)
            self.assertNotIn("TOPSECRET_ENV", receipts_text)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_keyboard_interrupt_propagates_and_persists_earlier_healthy_metadata(self):
        routes = {
            "/repos/octo/demo": (200, json.dumps({"stargazers_count": 9}).encode()),
        }
        srv, base = _start_http_server(routes)
        try:
            c1 = self.eng.add("github", "first", {"repo": "octo/demo", "api_base": base}, metrics=["github.stars"])
            c2 = self.eng.add(
                "pypi", "second", {"package": "demo-pkg", "api_base": base},
                metrics=["pypi.downloads_daily_with_mirrors"],
            )

            with mock.patch.object(PyPI, "collect", side_effect=KeyboardInterrupt()):
                with self.assertRaises(KeyboardInterrupt):
                    self.eng.collect()

            saved = json.loads(self.eng.cfile.read_text(encoding="utf-8"))["connections"]
            self.assertEqual(saved[c1["id"]]["last_status"], "ok")
            self.assertIsNotNone(saved[c1["id"]]["last_collected"])
            self.assertIsNone(saved[c2["id"]]["last_status"])
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
