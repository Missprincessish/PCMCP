"""Regression tests for batched JSONL writes, per-file locks, and lock-free chunks.json snapshots."""
from __future__ import annotations

import collections
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from pcmcp_swarm import util
from pcmcp_swarm.drive import api, inventory, planfile, runs, swarm
from pcmcp_swarm.drive.fake import FakeDrive, seed_demo
from pcmcp_swarm.drive.selftest import sample_plan


class TestAppendJsonlBatch(unittest.TestCase):
    def test_append_jsonl_batch_single_fsync_and_wrapper(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sub" / "items.jsonl"
            real_fsync = os.fsync
            fsync_calls = []

            def spy_fsync(fd):
                fsync_calls.append(fd)
                return real_fsync(fd)

            with mock.patch("os.fsync", side_effect=spy_fsync):
                util.append_jsonl_batch(p, [{"i": i, "v": f"item-{i}"} for i in range(10)])
                self.assertEqual(len(fsync_calls), 1)

                util.append_jsonl_batch(p, [])
                self.assertEqual(len(fsync_calls), 1)

                util.append_jsonl(p, {"i": 10, "v": "item-10"})
                self.assertEqual(len(fsync_calls), 2)

            rows = util.read_jsonl(p)
            self.assertEqual(len(rows), 11)
            self.assertEqual([r["i"] for r in rows], list(range(11)))

    def test_per_path_locks_do_not_block_distinct_files(self):
        with tempfile.TemporaryDirectory() as td:
            file_a = Path(td) / "intents.jsonl"
            file_b = Path(td) / "events.jsonl"
            entered_a = threading.Event()
            release_a = threading.Event()
            done_b = threading.Event()
            real_fsync = os.fsync
            fd_to_path: dict[int, str] = {}
            real_open = open

            def spy_open(file, *args, **kwargs):
                f = real_open(file, *args, **kwargs)
                fd_to_path[f.fileno()] = os.path.realpath(file)
                return f

            def slow_a_fsync(fd):
                if fd_to_path.get(fd) == os.path.realpath(file_a):
                    entered_a.set()
                    self.assertTrue(release_a.wait(timeout=5.0))
                return real_fsync(fd)

            with mock.patch("builtins.open", side_effect=spy_open), mock.patch("os.fsync", side_effect=slow_a_fsync):
                t_a = threading.Thread(target=util.append_jsonl_batch, args=(file_a, [{"k": "a"}]))
                t_a.start()
                self.assertTrue(entered_a.wait(timeout=5.0))

                def write_b():
                    util.append_jsonl_batch(file_b, [{"k": "b"}])
                    done_b.set()

                t_b = threading.Thread(target=write_b)
                t_b.start()
                self.assertTrue(done_b.wait(timeout=2.0), "write to distinct file blocked behind file_a lock")
                release_a.set()
                t_a.join(timeout=5.0)
                t_b.join(timeout=5.0)

            self.assertEqual(util.read_jsonl(file_a), [{"k": "a"}])
            self.assertEqual(util.read_jsonl(file_b), [{"k": "b"}])


class TestReceiptLogWriteBatch(unittest.TestCase):
    def test_write_batch_chain_mirror_and_failure_safety(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "20261210-120000"
            run_dir.mkdir()
            mirror = Path(td) / "logs" / "drive_operations.jsonl"
            log = runs.ReceiptLog(run_dir, mirror=mirror)

            real_fsync = os.fsync
            fsync_count = 0

            def spy_fsync(fd):
                nonlocal fsync_count
                fsync_count += 1
                return real_fsync(fd)

            with mock.patch("os.fsync", side_effect=spy_fsync):
                res = log.write_batch([{"op_id": f"op-{i}", "ok": True} for i in range(5)])
                self.assertEqual(len(res), 5)
                self.assertEqual(fsync_count, 2)  # 1 for receipts.jsonl + 1 for mirror
                self.assertEqual(log.write_batch([]), [])
                self.assertEqual(fsync_count, 2)

            ok, n, err = runs.verify_chain(run_dir / "receipts.jsonl")
            self.assertTrue(ok, err)
            self.assertEqual(n, 5)
            mirror_rows = util.read_jsonl(mirror)
            self.assertEqual(len(mirror_rows), 5)
            self.assertTrue(all(r["run"] == run_dir.name for r in mirror_rows))

            saved_prev = log.prev
            saved_count = log.count

            with mock.patch.object(runs, "append_jsonl_batch", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    log.write_batch([{"op_id": "op-fail", "ok": True}])

            # In-memory chain state must not advance on write failure
            self.assertEqual(log.prev, saved_prev)
            self.assertEqual(log.count, saved_count)

            # Subsequent single write and batch write continue the chain cleanly
            r6 = log.write({"op_id": "op-6", "ok": True})
            self.assertEqual(r6["seq"], 6)
            r78 = log.write_batch([{"op_id": "op-7", "ok": True}, {"op_id": "op-8", "ok": True}])
            self.assertEqual([r["seq"] for r in r78], [7, 8])
            ok, n, err = runs.verify_chain(run_dir / "receipts.jsonl")
            self.assertTrue(ok, err)
            self.assertEqual(n, 8)


class TestRunnerAndRollbackBatchFsync(unittest.TestCase):
    def test_once_per_batch_fsync_and_intents_before_dispatch(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            fake = FakeDrive(rate_limit_every=0, latency_ms=0)
            scope = seed_demo(fake, 80)
            url = fake.start()
            try:
                before = fake.listing(scope)
                cfg = {"data_dir": str(tmp / "data")}
                dcfg = {
                    "api_base": url,
                    "auth": "none",
                    "pools": {"A": 2, "B": 2, "E": 2},
                    "batch_size": 15,
                    "chunk_max_attempts": 3,
                    "edits_per_minute": 100000,
                    "max_retries": 2,
                    "backoff_base_seconds": 0.01,
                    "backoff_max_seconds": 0.02,
                    "status_interval_seconds": 60.0,
                    "screenshot_interval_seconds": 0,
                    "rollback_holding_folder": "_PCMCP_HOLDING",
                }
                fmap = {
                    "review_folder": "Needs Review",
                    "folders": [
                        {"path": "Projects"},
                        {"path": "Projects/Synomize"},
                        {"path": "Projects/Personal AI"},
                        {"path": "Projects/SynASH Intelligence"},
                        {"path": "3D assets"},
                        {"path": "Pics & Videos"},
                        {"path": "College"},
                        {"path": "Financial"},
                        {"path": "SynHumanity Labs"},
                        {"path": "Needs Review"},
                    ],
                    "never_move_rules": [],
                }
                run_dir = tmp / "run1"
                run_dir.mkdir()

                def client_factory(on_retry=None):
                    return api.DriveClient(dcfg, on_retry=on_retry)

                inv = inventory.export(client_factory(), scope)
                plan = sample_plan(inv, fmap)
                cmd = {"command_id": "cmd-test-run", "issued_by": "unittest"}

                runner = swarm.Runner(cfg, dcfg, client_factory, run_dir, cmd, plan, inv, fmap)
                intents_path = os.path.realpath(run_dir / "intents.jsonl")
                receipts_path = os.path.realpath(run_dir / "receipts.jsonl")
                mirror_path = os.path.realpath(tmp / "data" / "logs" / "drive_operations.jsonl")
                rollback_path = os.path.realpath(run_dir / "rollback_receipts.jsonl")

                fsync_by_path: collections.Counter[str] = collections.Counter()
                real_fsync = os.fsync
                real_open = open
                real_os_open = os.open
                fd_map: dict[int, str] = {}
                fd_lock = threading.Lock()

                def spy_open(file, *args, **kwargs):
                    f = real_open(file, *args, **kwargs)
                    if not isinstance(file, int):
                        with fd_lock:
                            fd_map[f.fileno()] = os.path.realpath(file)
                    return f

                def spy_os_open(path, *args, **kwargs):
                    fd = real_os_open(path, *args, **kwargs)
                    with fd_lock:
                        fd_map[fd] = os.path.realpath(path)
                    return fd

                def spy_fsync(fd):
                    with fd_lock:
                        p = fd_map.get(fd)
                    if p:
                        fsync_by_path[p] += 1
                    return real_fsync(fd)

                batch_calls = 0
                intents_checked = 0
                orig_batch = runner.client.batch

                def spy_batch(calls):
                    nonlocal batch_calls, intents_checked
                    batch_calls += 1
                    # Intents must already be durably flushed to intents.jsonl before batch dispatch
                    self.assertGreaterEqual(fsync_by_path[intents_path], batch_calls)
                    intents_checked += 1
                    return orig_batch(calls)

                runner.client.batch = spy_batch

                with mock.patch("builtins.open", side_effect=spy_open), mock.patch("os.open", side_effect=spy_os_open), mock.patch("os.fsync", side_effect=spy_fsync):
                    st = runner.execute()

                self.assertEqual(st["state"], "done")
                self.assertEqual(st["errors"], 0)
                self.assertEqual(st["refused"], 0)
                planned = sum(runner.compiled["totals"].values())
                self.assertGreater(planned, 50)
                self.assertEqual(intents_checked, batch_calls)
                self.assertGreater(batch_calls, 0)
                # Exactly 1 fsync per batch for intents, receipts, and drive_operations mirror
                self.assertEqual(fsync_by_path[intents_path], batch_calls)
                self.assertEqual(fsync_by_path[receipts_path], batch_calls)
                self.assertEqual(fsync_by_path[mirror_path], batch_calls)
                # Guard against regression to per-item fsync
                self.assertLess(fsync_by_path[intents_path], planned // 2)
                self.assertLess(fsync_by_path[receipts_path], planned // 2)
                self.assertLess(fsync_by_path[mirror_path], planned // 2)

                ok, n, err = runs.verify_chain(run_dir / "receipts.jsonl")
                self.assertTrue(ok, err)
                self.assertEqual(n, planned)

                # Now verify Rollback fsyncs once per batch
                rb_cmd = {"command_id": "cmd-test-rb", "issued_by": "unittest"}
                rb = swarm.Rollback(cfg, dcfg, client_factory, run_dir, rb_cmd, inv)
                rb_batches = 0
                orig_rb_batch = rb.client.batch

                def spy_rb_batch(calls):
                    nonlocal rb_batches
                    rb_batches += 1
                    return orig_rb_batch(calls)

                rb.client.batch = spy_rb_batch
                fsync_by_path.clear()

                with mock.patch("builtins.open", side_effect=spy_open), mock.patch("os.open", side_effect=spy_os_open), mock.patch("os.fsync", side_effect=spy_fsync):
                    rb_st = rb.execute()

                self.assertEqual(rb_st["state"], "done")
                self.assertEqual(rb_st["errors"], 0)
                self.assertEqual(fake.listing(scope), before)
                self.assertGreater(rb_batches, 0)
                self.assertEqual(fsync_by_path[rollback_path], rb_batches)
                self.assertLess(fsync_by_path[rollback_path], planned // 2)

                ok, n, err = runs.verify_chain(run_dir / "rollback_receipts.jsonl")
                self.assertTrue(ok, err)
                self.assertEqual(n, planned)
            finally:
                fake.stop()


class TestEngineWriteStatusConcurrency(unittest.TestCase):
    def test_write_status_releases_chunk_lock_before_write_json(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run_status"
            run_dir.mkdir()
            dcfg = {
                "pools": {"A": 1, "B": 1, "E": 1},
                "batch_size": 10,
                "chunk_max_attempts": 2,
                "status_interval_seconds": 10.0,
            }

            class DummyClient:
                requests_sent = 0

            eng = swarm.Engine({}, dcfg, lambda _cb: DummyClient(), run_dir, {"command_id": "cmd-1", "issued_by": "test"}, "run")
            eng.chunks["A-00001"] = {
                "lead": "A",
                "status": "running",
                "items": 5,
                "dealt_to": "A1",
                "attempts": 1,
                "bots": ["A1"],
                "error": None,
            }

            in_chunks_write = threading.Event()
            allow_chunks_write = threading.Event()
            real_write_json = runs.write_json

            def slow_write_json(path, obj):
                if Path(path).name == "chunks.json":
                    in_chunks_write.set()
                    self.assertTrue(allow_chunks_write.wait(timeout=5.0))
                return real_write_json(path, obj)

            with mock.patch.object(runs, "write_json", side_effect=slow_write_json):
                writer = threading.Thread(target=eng.write_status)
                writer.start()
                self.assertTrue(in_chunks_write.wait(timeout=5.0))

                # chunk_lock MUST NOT be held while runs.write_json executes
                acquired = eng.chunk_lock.acquire(timeout=1.0)
                self.assertTrue(acquired, "Engine.write_status held chunk_lock during runs.write_json")
                try:
                    eng.chunks["A-00001"]["status"] = "done"
                    eng.chunks["A-00001"]["bots"].append("A2")
                finally:
                    eng.chunk_lock.release()

                allow_chunks_write.set()
                writer.join(timeout=5.0)

            # Snapshot written to disk should reflect pre-mutation state (proving deep snapshot copy)
            saved = util.read_json(run_dir / "chunks.json")
            c_saved = saved["sessions"]["cmd-1"]["chunks"]["A-00001"]
            self.assertEqual(c_saved["status"], "running")
            self.assertEqual(c_saved["bots"], ["A1"])

            # Concurrent write_status calls must serialize cleanly without .tmp collisions
            errors = []

            def storm():
                try:
                    for _ in range(15):
                        eng.write_status()
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=storm) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10.0)
            self.assertEqual(errors, [])
            final_saved = util.read_json(run_dir / "chunks.json")
            self.assertEqual(final_saved["sessions"]["cmd-1"]["chunks"]["A-00001"]["status"], "done")
            self.assertEqual(final_saved["sessions"]["cmd-1"]["chunks"]["A-00001"]["bots"], ["A1", "A2"])


if __name__ == "__main__":
    unittest.main()
