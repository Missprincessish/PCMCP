"""Regression tests for atomic writes, SQLite WAL mode, scoped collect locks, HTTP 503 mapping, and app-session lifecycle."""
from __future__ import annotations

import http.client
import json
import os
import sqlite3
import stat
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from pcmcp_swarm import config as config_mod
from pcmcp_swarm import util
from pcmcp_swarm.analytics import api, game, reporting
from pcmcp_swarm.analytics.connectors import make_sample
from pcmcp_swarm.analytics.core import Core
from pcmcp_swarm.analytics.engine import Engine
from pcmcp_swarm.analytics.store import Store
from pcmcp_swarm.drive import api as drive_api
from pcmcp_swarm.drive import trigger as drive_trigger


def _http_req(port, method, path, headers=None, body=None, timeout=10):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    h = {"Host": f"127.0.0.1:{port}"}
    h.update(headers or {})
    conn.request(method, path, body=body, headers=h)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    return resp.status, json.loads(raw.decode("utf-8")) if raw else None


class TestAtomicWrites(unittest.TestCase):
    def test_concurrent_atomic_write_json_stress(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "state.json"
            n_threads = 6
            writes_per_thread = 40
            barrier = threading.Barrier(n_threads)
            errors = []

            def worker(tid):
                try:
                    barrier.wait()
                    for i in range(writes_per_thread):
                        util.atomic_write_json(target, {"thread": tid, "seq": i})
                except BaseException as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(t,)) for t in range(n_threads)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            data = json.loads(target.read_text(encoding="utf-8"))
            self.assertIn("thread", data)
            self.assertIn("seq", data)
            leftovers = [p.name for p in Path(td).iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

    def test_atomic_write_text_mode_0600_and_error_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            secret_file = Path(td) / "nested" / "secret.txt"
            util.atomic_write_text(secret_file, "top-secret\n", mode=0o600)
            self.assertEqual(secret_file.read_text(encoding="utf-8"), "top-secret\n")
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(secret_file.stat().st_mode), 0o600)

            # Replacing onto an existing directory raises OSError and must clean up its temp file
            dir_target = Path(td) / "already_a_dir"
            dir_target.mkdir()
            with self.assertRaises(OSError):
                util.atomic_write_text(dir_target, "fail\n", mode=0o600)
            leftovers = [p.name for p in Path(td).iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

    def test_drive_token_and_trigger_setup_atomic_0600(self):
        with tempfile.TemporaryDirectory() as td:
            tok_path = Path(td) / "drive_token.json"
            code_path = Path(td) / "trigger_code.sha256"
            drive_api._save_token({"token_file": str(tok_path)}, {"access_token": "abc", "expires_in": 3600})
            self.assertEqual(json.loads(tok_path.read_text(encoding="utf-8"))["access_token"], "abc")
            code = drive_trigger.setup({"code_hash_file": str(code_path)})
            self.assertTrue(code.startswith("PCMCP-"))
            self.assertEqual(len(code_path.read_text(encoding="utf-8").strip()), 64)
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(tok_path.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(code_path.stat().st_mode), 0o600)
            leftovers = [p.name for p in Path(td).iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

    def test_reporting_history_and_game_atomic_writes(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = config_mod.defaults(Path(td))
            paths = config_mod.data_paths(cfg)
            paths["analytics"].mkdir(parents=True, exist_ok=True)
            reporting._record_history(paths, "sent", {"event": "pcmcp_active_day"})
            hist = reporting.history(paths, limit=10)
            self.assertEqual(len(hist), 1)
            self.assertEqual(hist[0]["result"], "sent")
            game.save_config(paths, game.load_config(paths))
            leftovers = [p.name for p in paths["analytics"].iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])


class TestStoreAndCoreWAL(unittest.TestCase):
    def test_store_enables_wal_and_allows_concurrent_reads_during_write_tx(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "metrics.db"
            receipts = Path(td) / "receipts.jsonl"

            s1 = Store(db_path)
            c1 = Core(s1, receipts)
            try:
                mode = s1.db.execute("PRAGMA journal_mode").fetchone()[0]
                busy = s1.db.execute("PRAGMA busy_timeout").fetchone()[0]
                sync = s1.db.execute("PRAGMA synchronous").fetchone()[0]
                self.assertEqual(str(mode).lower(), "wal")
                self.assertEqual(int(busy), 30000)
                self.assertEqual(int(sync), 1)  # NORMAL

                s1.add([make_sample("c1", "pypi", "pypi.downloads_daily_with_mirrors", 42, "downloads", "gauge",
                                    {"package": "pcmcp", "day": "2026-12-01"})])
                c1.add_rule({"id": "r1", "source": "c1", "comparison": "changed"})
            finally:
                s1.close()

            # Hold an active write transaction open on a separate connection
            writer = sqlite3.connect(str(db_path), timeout=30.0, isolation_level=None)
            try:
                writer.execute("BEGIN IMMEDIATE")
                writer.execute(
                    "INSERT INTO samples(connection,source,metric,value,unit,kind,ts,dims) VALUES(?,?,?,?,?,?,?,?)",
                    ("c1", "pypi", "pypi.downloads_daily_with_mirrors", 99.0, "downloads", "gauge",
                     "2026-12-02T00:00:00.000000Z", '{"day": "2026-12-02", "package": "pcmcp"}'),
                )

                # Opening a second Store + Core and reading must succeed immediately under WAL without locking
                s2 = Store(db_path)
                c2 = Core(s2, receipts)
                try:
                    self.assertEqual(s2.count(), 1)
                    self.assertEqual(len(s2.latest("c1")), 1)
                    self.assertEqual(len(c2.rules()), 1)
                    self.assertEqual(c2.source_status_all(), [])
                finally:
                    s2.close()

                writer.execute("COMMIT")
            finally:
                writer.close()

            s3 = Store(db_path)
            try:
                self.assertEqual(s3.count(), 2)
            finally:
                s3.close()


class TestScopedCollectLocksAnd503(unittest.TestCase):
    def test_mutations_complete_immediately_during_slow_collect_and_are_preserved(self):
        collect_started = threading.Event()
        release_collect = threading.Event()

        class SlowGitHubHandler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                collect_started.set()
                release_collect.wait(timeout=10)
                body = json.dumps({"stargazers_count": 123, "forks_count": 7, "open_issues_count": 2}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        fixture = ThreadingHTTPServer(("127.0.0.1", 0), SlowGitHubHandler)
        fixture_port = fixture.server_address[1]
        fixture_thread = threading.Thread(target=fixture.serve_forever, daemon=True)
        fixture_thread.start()

        with tempfile.TemporaryDirectory() as td:
            cfg = config_mod.defaults(Path(td))
            paths = config_mod.data_paths(cfg)
            paths["analytics"].mkdir(parents=True, exist_ok=True)
            eng = Engine(cfg, paths)
            rec = eng.add(
                "github",
                "Initial Name",
                {"repo": "demo/proj", "api_base": f"http://127.0.0.1:{fixture_port}"},
                metrics=["github.stars"],
            )
            cid = rec["id"]
            eng.close()

            srv = api.Server(cfg, paths, port=0, allow_manage=True)
            srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
            srv_thread.start()
            auth_headers = {"Authorization": f"Bearer {srv.token}", "Content-Type": "application/json"}

            collect_result = {}

            def run_collect():
                try:
                    collect_result["resp"] = _http_req(
                        srv.port, "POST", f"/v1/connections/{cid}/collect", headers=auth_headers, body=b"{}", timeout=15
                    )
                except BaseException as exc:
                    collect_result["error"] = exc

            try:
                ct = threading.Thread(target=run_collect)
                ct.start()
                self.assertTrue(collect_started.wait(timeout=5), "slow fixture server was never reached")

                # Mutations must complete while collect is still blocked on the network
                t0 = time.monotonic()
                st_meta, meta_body = _http_req(
                    srv.port,
                    "POST",
                    f"/v1/connections/{cid}/meta",
                    headers=auth_headers,
                    body=json.dumps({"label": "Renamed While Collecting", "project": "Alpha"}).encode("utf-8"),
                    timeout=3,
                )
                st_en, en_body = _http_req(
                    srv.port,
                    "POST",
                    f"/v1/connections/{cid}/enabled",
                    headers=auth_headers,
                    body=json.dumps({"enabled": False}).encode("utf-8"),
                    timeout=3,
                )
                elapsed = time.monotonic() - t0
                self.assertEqual(st_meta, 200)
                self.assertEqual(meta_body["label"], "Renamed While Collecting")
                self.assertEqual(meta_body["params"].get("project"), "Alpha")
                self.assertEqual(st_en, 200)
                self.assertFalse(en_body["enabled"])
                self.assertLess(elapsed, 2.0)

                # Now let the slow collect finish
                release_collect.set()
                ct.join(timeout=10)
                self.assertNotIn("error", collect_result)
                st_col, col_body = collect_result["resp"]
                self.assertEqual(st_col, 200)
                self.assertEqual(col_body["results"][0]["status"], "ok")

                # Verify updated metadata & enabled state survived collect's final save
                st_list, list_body = _http_req(srv.port, "GET", "/v1/connections", headers={"Authorization": f"Bearer {srv.token}"})
                self.assertEqual(st_list, 200)
                conn_after = list_body["connections"][0]
                self.assertEqual(conn_after["label"], "Renamed While Collecting")
                self.assertEqual(conn_after["params"].get("project"), "Alpha")
                self.assertFalse(conn_after["enabled"])
                self.assertIsNotNone(conn_after["last_collected"])
                self.assertEqual(conn_after["last_status"], "ok")
            finally:
                release_collect.set()
                srv.shutdown()
                srv.server_close()
                fixture.shutdown()
                fixture.server_close()

    def test_sqlite_lock_operational_error_maps_to_http_503(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = config_mod.defaults(Path(td))
            paths = config_mod.data_paths(cfg)
            srv = api.Server(cfg, paths, port=0, allow_manage=False)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            headers = {"Authorization": f"Bearer {srv.token}"}
            try:
                with mock.patch.object(api, "route", side_effect=sqlite3.OperationalError("database is locked")):
                    st, body = _http_req(srv.port, "GET", "/v1/connections", headers=headers)
                    self.assertEqual(st, 503)
                    self.assertIn("retry", body["error"].lower())

                with mock.patch.object(api, "route", side_effect=sqlite3.OperationalError("no such table: bogus")):
                    st, body = _http_req(srv.port, "GET", "/v1/connections", headers=headers)
                    self.assertEqual(st, 500)
                    self.assertEqual(body["error"], "internal error")
            finally:
                srv.shutdown()
                srv.server_close()


class TestAppSessionAndServeLifecycle(unittest.TestCase):
    def test_write_app_session_creates_fresh_analytics_dir_with_0600(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = config_mod.defaults(Path(td) / "fresh_data")
            paths = config_mod.data_paths(cfg)
            self.assertFalse(paths["analytics"].exists())

            session_file = api.write_app_session(paths, 8765, "tok-abc")
            self.assertTrue(session_file.is_file())
            self.assertEqual(session_file, paths["analytics"] / "app-session.json")
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(session_file.stat().st_mode), 0o600)
            rec = json.loads(session_file.read_text(encoding="utf-8"))
            self.assertEqual(rec["port"], 8765)
            self.assertEqual(rec["token"], "tok-abc")
            self.assertEqual(rec["pid"], os.getpid())

    def test_serve_shutdown_sets_stop_event_and_removes_own_session_file(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = config_mod.defaults(Path(td) / "fresh_serve")
            paths = config_mod.data_paths(cfg)
            captured = {}
            ready = threading.Event()
            auto_exited = threading.Event()
            real_server_cls = api.Server

            class CapturingServer(real_server_cls):
                def __init__(self, *a, **kw):
                    super().__init__(*a, **kw)
                    captured["srv"] = self

                def serve_forever(self, poll_interval=0.05):
                    ready.set()
                    return super().serve_forever(poll_interval=poll_interval)

            def fake_auto_collect(srv, hours, stop, first_delay=60, period=None):
                captured["stop"] = stop
                stop.wait(timeout=10)
                auto_exited.set()

            with mock.patch.object(api, "Server", CapturingServer), mock.patch.object(api, "_auto_collect", fake_auto_collect):
                t = threading.Thread(
                    target=api.serve,
                    kwargs=dict(cfg=cfg, paths=paths, port=0, allow_manage=True, out=lambda _: None,
                                auto_collect_hours=1, app_session=True),
                )
                t.start()
                self.assertTrue(ready.wait(timeout=5))
                session_file = paths["analytics"] / "app-session.json"
                self.assertTrue(session_file.is_file())
                captured["srv"].shutdown()
                t.join(timeout=5)

            self.assertTrue(captured["stop"].is_set())
            self.assertTrue(auto_exited.wait(timeout=5))
            self.assertFalse(session_file.exists())

    def test_serve_shutdown_does_not_remove_other_pid_session_file(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = config_mod.defaults(Path(td) / "other_pid")
            paths = config_mod.data_paths(cfg)
            captured = {}
            ready = threading.Event()
            real_server_cls = api.Server

            class CapturingServer(real_server_cls):
                def __init__(self, *a, **kw):
                    super().__init__(*a, **kw)
                    captured["srv"] = self

                def serve_forever(self, poll_interval=0.05):
                    ready.set()
                    return super().serve_forever(poll_interval=poll_interval)

            with mock.patch.object(api, "Server", CapturingServer):
                t = threading.Thread(
                    target=api.serve,
                    kwargs=dict(cfg=cfg, paths=paths, port=0, allow_manage=True, out=lambda _: None,
                                auto_collect_hours=0, app_session=True),
                )
                t.start()
                self.assertTrue(ready.wait(timeout=5))
                session_file = paths["analytics"] / "app-session.json"
                util.atomic_write_json(session_file, {"port": 9999, "token": "other", "pid": os.getpid() + 99999}, mode=0o600)
                captured["srv"].shutdown()
                t.join(timeout=5)

            self.assertTrue(session_file.is_file())
            self.assertEqual(json.loads(session_file.read_text(encoding="utf-8"))["pid"], os.getpid() + 99999)


if __name__ == "__main__":
    unittest.main()
