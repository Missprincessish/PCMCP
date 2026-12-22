"""Unit and regression tests for batched Core.ingest() SQLite writes and receipt fsyncs."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pcmcp_swarm.analytics.core import Core, _EVENT_ID_CHUNK_SIZE, observation
from pcmcp_swarm.analytics.store import Store
from pcmcp_swarm.util import append_jsonl, append_jsonl_batch, read_jsonl


class _CountingDB:
    """Proxy around sqlite3.Connection that counts execute() and executemany() calls."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        self.execute_calls = 0
        self.executemany_calls = 0

    def reset(self):
        self.execute_calls = 0
        self.executemany_calls = 0

    def execute(self, *args, **kwargs):
        self.execute_calls += 1
        return self._conn.execute(*args, **kwargs)

    def executemany(self, *args, **kwargs):
        self.executemany_calls += 1
        return self._conn.executemany(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._conn, name)


class AppendJsonlBatchTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_empty_input_is_noop_without_fsync(self):
        target = self.tmp / "nested" / "receipts.jsonl"
        with mock.patch("os.fsync", wraps=os.fsync) as fsync_mock:
            append_jsonl_batch(target, [])
            append_jsonl_batch(target, (x for x in ()))
        self.assertEqual(fsync_mock.call_count, 0)
        self.assertFalse(target.exists())
        self.assertFalse(target.parent.exists())

    def test_multi_record_single_fsync_and_exact_format(self):
        records = [
            {"b": 2, "a": "hello", "u": "café"},
            {"z": [1, 2, 3], "k": None},
            {"nested": {"y": True, "x": False}},
        ]
        p_single = self.tmp / "single.jsonl"
        p_many = self.tmp / "many.jsonl"

        for r in records:
            append_jsonl(p_single, r)

        with mock.patch("os.fsync", wraps=os.fsync) as fsync_mock:
            append_jsonl_batch(p_many, records)

        self.assertEqual(fsync_mock.call_count, 1)
        self.assertEqual(p_many.read_text(encoding="utf-8"), p_single.read_text(encoding="utf-8"))
        self.assertEqual(read_jsonl(p_many), records)


class CoreIngestTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.store = Store(self.tmp / "metrics.db")
        self.receipts_path = self.tmp / "receipts.jsonl"
        self.core = Core(self.store, self.receipts_path)

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def test_lifecycle_new_unchanged_modified_removed_readded_and_stale(self):
        self.core.add_rule({"id": "on-add", "source": "src", "comparison": "added"})
        self.core.add_rule({"id": "on-change", "source": "src", "comparison": "changed", "field": "v"})
        self.core.add_rule({"id": "on-remove", "source": "src", "comparison": "removed"})
        self.core.add_rule({"id": "high-v", "source": "src", "comparison": "above", "field": "v", "threshold": 50})

        # 1. Initial ingest: 2 added, 1 crosses threshold > 50
        st1 = self.core.ingest("src", [
            observation("a", {"v": 10}, "2026-01-01T00:00:00.000000Z"),
            observation("b", {"v": 60}, "2026-01-01T00:00:00.000000Z"),
        ], complete=True)
        self.assertEqual(st1, {
            "observed": 2, "added": 2, "changed": 0, "removed": 0,
            "unchanged": 0, "stale_ignored": 0, "alerts": 3,
        })

        # 2. Unchanged ingest (complete=True): no changes, no alerts
        st2 = self.core.ingest("src", [
            observation("a", {"v": 10}, "2026-01-02T00:00:00.000000Z"),
            observation("b", {"v": 60}, "2026-01-02T00:00:00.000000Z"),
        ], complete=True)
        self.assertEqual(st2, {
            "observed": 2, "added": 0, "changed": 0, "removed": 0,
            "unchanged": 2, "stale_ignored": 0, "alerts": 0,
        })

        # 3. Mixed batch: a modified (crosses >50), b stale-ignored, c added, complete=False
        st3 = self.core.ingest("src", [
            observation("a", {"v": 75}, "2026-01-03T00:00:00.000000Z"),
            observation("b", {"v": 1}, "2025-12-31T00:00:00.000000Z"),
            observation("c", {"v": 5}, "2026-01-03T00:00:00.000000Z"),
        ], complete=False)
        self.assertEqual(st3, {
            "observed": 3, "added": 1, "changed": 1, "removed": 0,
            "unchanged": 0, "stale_ignored": 1, "alerts": 3,
        })

        # Verify receipt order for batch 3: change(a), alerts(a), stale_ignored(b), change(c), alert(c), observed
        all_receipts = read_jsonl(self.receipts_path)
        batch3_receipts = all_receipts[7:]  # batch1 had 6 (2 change + 3 alert + 1 obs), batch2 had 1 (obs)
        self.assertEqual(
            [(r["kind"], r.get("entity"), r.get("rule")) for r in batch3_receipts],
            [
                ("change", "a", None),
                ("alert", "a", "high-v"),
                ("alert", "a", "on-change"),
                ("stale_ignored", "b", None),
                ("change", "c", None),
                ("alert", "c", "on-add"),
                ("observed", None, None),
            ],
        )

        # 4. Complete=True without b and c -> b and c removed
        st4 = self.core.ingest("src", [
            observation("a", {"v": 75}, "2026-01-04T00:00:00.000000Z"),
        ], complete=True)
        self.assertEqual(st4, {
            "observed": 1, "added": 0, "changed": 0, "removed": 2,
            "unchanged": 1, "stale_ignored": 0, "alerts": 2,
        })
        states_map = {s["entity"]: s for s in self.core.states("src")}
        self.assertEqual(states_map["a"]["status"], "present")
        self.assertEqual(states_map["b"]["status"], "deleted")
        self.assertEqual(states_map["c"]["status"], "deleted")

        # 5. Re-add deleted entity c -> ctype='added', previous=None
        st5 = self.core.ingest("src", [
            observation("c", {"v": 5}, "2026-01-05T00:00:00.000000Z"),
        ], complete=False)
        self.assertEqual(st5["added"], 1)
        self.assertEqual(st5["alerts"], 1)
        latest_c = [c for c in self.core.changes("src", limit=20) if c["entity"] == "c"][0]
        self.assertEqual(latest_c["type"], "added")
        self.assertIsNone(latest_c["previous"])
        self.assertEqual(latest_c["current"], {"v": 5})

    def test_duplicate_entities_within_single_batch(self):
        self.core.add_rule({"id": "any-change", "source": "s", "comparison": "changed"})
        st = self.core.ingest("s", [
            observation("x", {"v": 1}, "2026-01-02T00:00:00.000000Z"),
            observation("x", {"v": 1}, "2026-01-03T00:00:00.000000Z"),  # unchanged, updates in-memory observed_at
            observation("x", {"v": 9}, "2026-01-02T12:00:00.000000Z"),  # stale against 01-03
            observation("x", {"v": 2}, "2026-01-04T00:00:00.000000Z"),  # changed 1 -> 2
            observation("x", {"v": 3}, "2026-01-05T00:00:00.000000Z"),  # changed 2 -> 3
        ], complete=True)

        self.assertEqual(st, {
            "observed": 5, "added": 1, "changed": 2, "removed": 0,
            "unchanged": 1, "stale_ignored": 1, "alerts": 2,
        })
        states = self.core.states("s")
        self.assertEqual(len(states), 1)
        self.assertEqual(states[0]["fields"], {"v": 3})
        self.assertEqual(states[0]["observed_at"], "2026-01-05T00:00:00.000000Z")

        receipts = read_jsonl(self.receipts_path)
        self.assertEqual(
            [(r["kind"], r.get("change"), r.get("previous"), r.get("current")) for r in receipts],
            [
                ("change", "added", None, {"v": 1}),
                ("stale_ignored", None, None, None),
                ("change", "changed", {"v": 1}, {"v": 2}),
                ("alert", None, None, None),
                ("change", "changed", {"v": 2}, {"v": 3}),
                ("alert", None, None, None),
                ("observed", None, None, None),
            ],
        )

    def test_replayed_events_in_batch_and_across_batches_emit_no_duplicates(self):
        self.core.add_rule({"id": "any-add", "source": "s", "comparison": "added"})
        self.core.add_rule({"id": "any-change", "source": "s", "comparison": "changed"})
        t = "2026-01-01T00:00:00.000000Z"

        # In-batch replay: x goes 1->2, 2->1, 1->2 all at the same observed_at timestamp `t`.
        # The second 1->2 produces the exact same event_id as the first 1->2.
        st1 = self.core.ingest("s", [
            observation("x", {"v": 1}, t),
            observation("x", {"v": 2}, t),
            observation("x", {"v": 1}, t),
            observation("x", {"v": 2}, t),
        ], complete=False)
        self.assertEqual(st1["added"], 1)
        self.assertEqual(st1["changed"], 3)
        # Only 3 unique changes (add 1, 1->2, 2->1); the replayed 1->2 emits no change/alert.
        self.assertEqual(st1["alerts"], 3)
        self.assertEqual(len(self.core.changes("s", limit=20)), 3)
        receipts1 = read_jsonl(self.receipts_path)
        self.assertEqual(sum(1 for r in receipts1 if r["kind"] == "change"), 3)
        self.assertEqual(sum(1 for r in receipts1 if r["kind"] == "alert"), 3)

        # Cross-batch replay: delete x (complete=True with empty list), then re-add x with
        # the exact same fields and observed_at as the original add -> same event_id in DB.
        self.core.ingest("s", [], complete=True)
        before_changes = len(self.core.changes("s", limit=20))
        before_receipts = len(read_jsonl(self.receipts_path))

        st2 = self.core.ingest("s", [observation("x", {"v": 1}, t)], complete=False)
        self.assertEqual(st2["added"], 1)
        self.assertEqual(st2["alerts"], 0)
        self.assertEqual(len(self.core.changes("s", limit=20)), before_changes)
        new_receipts = read_jsonl(self.receipts_path)[before_receipts:]
        self.assertEqual([r["kind"] for r in new_receipts], ["observed"])

    def test_redaction_in_buffered_receipts_and_source_failed_immediate_write(self):
        secret = "SUPER_SECRET_TOKEN_XYZ"
        self.core.redact = [secret, "", None]
        self.core.add_rule({"id": "on-add", "source": "s", "comparison": "added"})

        self.core.ingest("s", [
            observation(f"file_{secret}.txt", {"note": f"has {secret}"}, "2026-01-02T00:00:00.000000Z"),
            observation(f"file_{secret}.txt", {"note": f"stale {secret}"}, "2026-01-01T00:00:00.000000Z"),
        ], complete=True)
        raw = self.receipts_path.read_text(encoding="utf-8")
        self.assertNotIn(secret, raw)
        self.assertIn("***", raw)

        with mock.patch("os.fsync", wraps=os.fsync) as fsync_mock:
            self.core.source_failed("s", f"failed with {secret}")
        self.assertEqual(fsync_mock.call_count, 1)
        self.assertNotIn(secret, self.receipts_path.read_text(encoding="utf-8"))

    def test_single_fsync_and_bounded_sql_across_chunk_boundary(self):
        self.core.add_rule({"id": "on-add", "source": "bulk", "comparison": "added"})
        self.core.add_rule({"id": "on-remove", "source": "bulk", "comparison": "removed"})

        counting_db = _CountingDB(self.store.db)
        self.core.db = counting_db

        def run_measured(source, obs, complete=True):
            traced = []
            self.store.db.set_trace_callback(traced.append)
            counting_db.reset()
            with mock.patch("os.fsync", wraps=os.fsync) as fsync_mock:
                st = self.core.ingest(source, obs, complete=complete)
            self.store.db.set_trace_callback(None)
            selects = [s for s in traced if s.lstrip().upper().startswith("SELECT")]
            return st, fsync_mock.call_count, len(traced), len(selects), counting_db.execute_calls, counting_db.executemany_calls

        small_n = 10
        large_n = _EVENT_ID_CHUNK_SIZE + 150  # 650 > 500 chunk size
        obs_small = [observation(f"f_{i:04d}.txt", {"size": i}, "2026-01-01T00:00:00.000000Z", "file") for i in range(small_n)]
        obs_large = [observation(f"f_{i:04d}.txt", {"size": i}, "2026-01-01T00:00:00.000000Z", "file") for i in range(large_n)]

        # 1. Small new batch
        st_s, fs_s, _, sel_s, ex_s, em_s = run_measured("small", obs_small)
        self.assertEqual(st_s["added"], small_n)
        self.assertEqual(fs_s, 1)

        # 2. Large new batch (> chunk size)
        st_l, fs_l, _, sel_l, ex_l, em_l = run_measured("bulk", obs_large)
        self.assertEqual(st_l["added"], large_n)
        self.assertEqual(st_l["alerts"], large_n)
        self.assertEqual(fs_l, 1)
        # SELECTs: 1 (rules) + 1 (states) + ceil(650/500)=2 (changes chunks) = 4
        self.assertEqual(sel_l, 4)
        self.assertEqual(ex_l, 5)  # 4 SELECTs + 1 source_status
        self.assertEqual(em_l, 2)  # states + changes

        # 3. Unchanged batch: identical O(1) SQL trace count for 10 vs 650 items
        _, fs_us, sql_us, sel_us, ex_us, em_us = run_measured("small", obs_small)
        _, fs_ul, sql_ul, sel_ul, ex_ul, em_ul = run_measured("bulk", obs_large)
        self.assertEqual(fs_us, 1)
        self.assertEqual(fs_ul, 1)
        self.assertEqual(sql_us, sql_ul)
        self.assertLessEqual(sql_ul, 6)
        self.assertEqual(sel_us, sel_ul)
        self.assertEqual(em_ul, 0)

        # 4. Bulk removal of all 650 entities (complete=True with empty list)
        st_rem, fs_rem, _, sel_rem, ex_rem, em_rem = run_measured("bulk", [], complete=True)
        self.assertEqual(st_rem["removed"], large_n)
        self.assertEqual(st_rem["alerts"], large_n)
        self.assertEqual(fs_rem, 1)
        self.assertEqual(sel_rem, 4)
        self.assertEqual(em_rem, 2)  # state_deletes + changes

        # 5. Cross-chunk replay of all 650 previously-added entities with identical timestamp
        st_rep, fs_rep, _, sel_rep, _, em_rep = run_measured("bulk", obs_large, complete=True)
        self.assertEqual(st_rep["added"], large_n)
        self.assertEqual(st_rep["alerts"], 0)
        self.assertEqual(fs_rep, 1)
        self.assertEqual(sel_rep, 4)
        self.assertEqual(em_rep, 1)  # states upserted, 0 changes inserted


if __name__ == "__main__":
    unittest.main()
