"""Regression tests for in-process bot dispatch, per-path batched JSONL writes,
per-bot health caching/concurrency, standalone bot CLI, and crash-resume parity."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from pcmcp_swarm import (
    config as config_mod,
    health,
    mcp_server,
    plans as plans_mod,
    registry as reg_mod,
    runner,
    scanner,
    util,
)
from pcmcp_swarm.bots import bot_a, bot_b, bot_c, bot_e, bot_s, common as bot_common


def _make_workspace(tmp: Path, n_files: int = 12):
    drive = tmp / "drive"
    data = tmp / "data"
    drive.mkdir(parents=True, exist_ok=True)
    for i in range(n_files):
        ext = [".txt", ".pdf", ".png", ".csv"][i % 4]
        (drive / f"doc_{i:03d}{ext}").write_text(f"payload-{i}\n", encoding="utf-8")
    cfg_path = tmp / "config.json"
    cfg = config_mod.load(str(cfg_path))
    cfg["data_dir"] = str(data)
    cfg["allowed_roots"] = [os.path.realpath(drive)]
    util.atomic_write_json(cfg_path, cfg)
    paths = config_mod.data_paths(cfg)
    for k in ("plans", "journal", "health", "quarantine", "screenshots"):
        paths[k].mkdir(parents=True, exist_ok=True)
    reg = reg_mod.build(cfg["fleet"])
    reg_mod.save(paths["registry"], reg)
    return cfg_path, cfg, paths, reg, drive


class TestInProcessDispatch(unittest.TestCase):
    def test_all_bot_modules_export_letter_and_handler_tables(self):
        expected = [
            (bot_a, "A", {"create_folder", "create_file"}),
            (bot_b, "B", {"copy", "move"}),
            (bot_c, "C", {"delete"}),
            (bot_e, "E", {"archive"}),
            (bot_s, "S", {"screenshot"}),
        ]
        for mod, letter, actions in expected:
            self.assertEqual(mod.LETTER, letter)
            self.assertEqual(set(mod.HANDLERS.keys()), actions)
            self.assertEqual(set(mod.UNDO_HANDLERS.keys()), actions)

    def test_standalone_cli_bot_b_stdin_stdout_contract(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _, _, paths, _, drive = _make_workspace(tmp, n_files=2)
            src = drive / "doc_000.txt"
            dst = drive / "copied.txt"
            order = {
                "schema": "pcmcp.order",
                "schema_version": 1,
                "plan_hash": "cli-test",
                "op_id": "op-cli-1",
                "bot": "B",
                "action": "copy",
                "params": {"src": str(src), "dst": str(dst)},
                "mode": "dry_run",
                "allowed_roots": [os.path.realpath(drive)],
                "quarantine_dir": str(paths["quarantine"]),
                "registry_path": str(paths["registry"]),
                "screenshots_dir": str(paths["screenshots"]),
            }
            r = subprocess.run(
                [sys.executable, "-m", "pcmcp_swarm.bots.bot_b"],
                input=json.dumps(order),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            rc = json.loads(r.stdout)
            self.assertEqual(rc["schema"], "pcmcp.receipt")
            self.assertEqual(rc["status"], "would_do")
            self.assertEqual(rc["letter"], "B")
            self.assertFalse(dst.exists())

            # Invalid JSON on stdin still returns a valid error receipt with exit code 0.
            r_bad = subprocess.run(
                [sys.executable, "-m", "pcmcp_swarm.bots.bot_b"],
                input="{not valid json",
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(r_bad.returncode, 0, r_bad.stderr)
            rc_bad = json.loads(r_bad.stdout)
            self.assertEqual(rc_bad["schema"], "pcmcp.receipt")
            self.assertEqual(rc_bad["status"], "error")

    def test_dispatch_order_error_containment_and_preloaded_registry(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _, _, paths, reg, drive = _make_workspace(tmp, n_files=1)

            def boom(order, mode):
                raise RuntimeError("synthetic handler crash")

            order = {
                "plan_hash": "p1",
                "op_id": "op-err",
                "bot": "B",
                "action": "copy",
                "params": {},
                "mode": "dry_run",
                "allowed_roots": [os.path.realpath(drive)],
                "quarantine_dir": str(paths["quarantine"]),
                "registry_path": str(tmp / "nonexistent_registry.json"),
                "screenshots_dir": str(paths["screenshots"]),
            }
            # Preloaded registry avoids reading registry_path from disk.
            rc = bot_common.dispatch_order("B", {"copy": boom}, {}, order, registry=reg)
            self.assertEqual(rc["schema"], "pcmcp.receipt")
            self.assertEqual(rc["status"], "error")
            self.assertIn("RuntimeError: synthetic handler crash", rc["error"])
            self.assertIn("trace", rc)
            self.assertEqual(rc["files"], [])

            # Hard rule 2: wrong bot letter is refused.
            wrong_letter = dict(order, bot="C", action="delete")
            rc_ref = bot_common.dispatch_order("B", bot_b.HANDLERS, bot_b.UNDO_HANDLERS, wrong_letter, registry=reg)
            self.assertEqual(rc_ref["status"], "refused")
            self.assertIn("letter-B", rc_ref["error"])

    def test_zero_subprocesses_by_default_and_flag_enables_subprocess(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _, cfg, paths, reg, drive = _make_workspace(tmp, n_files=8)
            plan, _ = scanner.build_plan(str(drive), cfg, reg, {"kind": "test", "by": "test"})
            plans_mod.save(paths, plan)
            plans_mod.record_approval(paths, plan["plan_hash"])

            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PCMCP_SUBPROCESS_BOTS", None)
                with mock.patch("subprocess.run") as m_run:
                    dry = runner.execute(paths, cfg, reg, plan, dry_run=True, log=lambda *_: None)
                    self.assertEqual(m_run.call_count, 0)
                    self.assertGreater(sum(dry["counts"].values()), 0)

                    exe = runner.execute(paths, cfg, reg, plan, dry_run=False, log=lambda *_: None)
                    self.assertEqual(m_run.call_count, 0)
                    self.assertIsNone(exe["halted"])

                    und = runner.undo(paths, cfg, reg, plan, log=lambda *_: None)
                    self.assertEqual(m_run.call_count, 0)
                    self.assertGreater(len(und["receipts"]), 0)

            # With PCMCP_SUBPROCESS_BOTS=1, call_bot spawns a subprocess.
            orig_run = subprocess.run
            calls = []

            def spy_run(*a, **kw):
                calls.append(a[0])
                return orig_run(*a, **kw)

            with mock.patch.dict(os.environ, {"PCMCP_SUBPROCESS_BOTS": "1"}, clear=False):
                with mock.patch("subprocess.run", side_effect=spy_run):
                    dry2 = runner.execute(paths, cfg, reg, plan, dry_run=True, log=lambda *_: None)
                    self.assertEqual(len(calls), len(plan["body"]["operations"]))
                    self.assertGreater(sum(dry2["counts"].values()), 0)

    def test_per_bot_health_concurrency_and_flush_semantics(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _, cfg, paths, reg, _ = _make_workspace(tmp, n_files=1)
            bots = ["B", "B1", "B1B", "B1B1"]
            ops_per_bot = 25
            errors = []

            def worker(bot_name: str):
                try:
                    for i in range(ops_per_bot):
                        health.heartbeat(paths, bot_name, f"op {i}", flush=False)
                        health.record(
                            paths,
                            {"bot": bot_name, "op_id": f"{bot_name}-{i}", "status": "done", "started_at": util.now_iso()},
                            flush=False,
                        )
                    health.heartbeat(paths, bot_name, "idle", flush=True)
                except Exception as e:  # noqa: BLE001
                    errors.append(e)

            threads = [threading.Thread(target=worker, args=(b,)) for b in bots]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            for b in bots:
                on_disk = util.read_json(paths["health"] / f"{b}.json")
                self.assertIsNotNone(on_disk)
                self.assertEqual(on_disk["ops_completed"], ops_per_bot)
                self.assertEqual(on_disk["last_activity"], "idle")

            # Errors flush immediately even when flush=False.
            health.record(
                paths,
                {"bot": "B", "op_id": "err-1", "status": "error", "error": "disk full", "started_at": util.now_iso()},
                flush=False,
            )
            on_disk_b = util.read_json(paths["health"] / "B.json")
            self.assertEqual(on_disk_b["errors"], 1)
            self.assertEqual(on_disk_b["last_error"]["op_id"], "err-1")

    def test_crash_resume_parity_and_green_swarm_meter(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cfg_path, cfg, paths, reg, drive = _make_workspace(tmp, n_files=16)
            plan, _ = scanner.build_plan(str(drive), cfg, reg, {"kind": "test", "by": "test"})
            plans_mod.save(paths, plan)
            plans_mod.record_approval(paths, plan["plan_hash"])

            env = dict(os.environ, PCMCP_CONFIG=str(cfg_path))
            env.pop("PCMCP_SUBPROCESS_BOTS", None)

            # Simulate power loss after 5 ops.
            r_crash = subprocess.run(
                [sys.executable, "-m", "pcmcp_swarm", "execute", plan["plan_hash"][:12], "--for-real"],
                env=dict(env, PCMCP_CRASH_AFTER_OPS="5"),
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(r_crash.returncode, 137, r_crash.stdout + r_crash.stderr)

            j_mid = util.read_jsonl(paths["journal"] / f"{plan['plan_hash']}.jsonl")
            done_mid = {x["op_id"] for x in j_mid if x["event"] == "done"}
            self.assertGreaterEqual(len(done_mid), 5)
            self.assertLess(len(done_mid), len(plan["body"]["operations"]))

            # Resume cleanly.
            r_resume = subprocess.run(
                [sys.executable, "-m", "pcmcp_swarm", "execute", plan["plan_hash"][:12], "--for-real"],
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(r_resume.returncode, 0, r_resume.stdout + r_resume.stderr)
            self.assertIn("halted: None", r_resume.stdout)

            j_final = util.read_jsonl(paths["journal"] / f"{plan['plan_hash']}.jsonl")
            done_counts = {}
            for rec in j_final:
                if rec["event"] == "done":
                    done_counts[rec["op_id"]] = done_counts.get(rec["op_id"], 0) + 1
            self.assertEqual(len(done_counts), len(plan["body"]["operations"]))
            self.assertEqual(set(done_counts.values()), {1})

            # swarm_meter reports GREEN fleet verdict.
            with mock.patch.dict(os.environ, {"PCMCP_CONFIG": str(cfg_path)}, clear=False):
                meter = json.loads(mcp_server.tool_meter({}))
            self.assertEqual(meter["fleet"], "GREEN", meter)

    def test_150_file_execute_reduces_runner_health_fsyncs_and_preserves_records(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _, cfg, paths, reg, drive = _make_workspace(tmp, n_files=150)
            plan, _ = scanner.build_plan(str(drive), cfg, reg, {"kind": "test", "by": "test"})
            plans_mod.save(paths, plan)
            plans_mod.record_approval(paths, plan["plan_hash"])

            orig_fsync = os.fsync
            orig_save_intent = bot_common.save_intent
            total_fsyncs = 0
            intent_fsyncs = 0

            def count_fsync(fd):
                nonlocal total_fsyncs
                total_fsyncs += 1
                return orig_fsync(fd)

            def count_intent(*a, **kw):
                nonlocal intent_fsyncs
                intent_fsyncs += 1
                return orig_save_intent(*a, **kw)

            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PCMCP_SUBPROCESS_BOTS", None)
                with mock.patch("os.fsync", side_effect=count_fsync), \
                     mock.patch.object(bot_common, "save_intent", side_effect=count_intent), \
                     mock.patch("pcmcp_swarm.bots.bot_a.save_intent", side_effect=count_intent), \
                     mock.patch("pcmcp_swarm.bots.bot_b.save_intent", side_effect=count_intent), \
                     mock.patch("pcmcp_swarm.bots.bot_c.save_intent", side_effect=count_intent), \
                     mock.patch("pcmcp_swarm.bots.bot_e.save_intent", side_effect=count_intent):
                    res = runner.execute(paths, cfg, reg, plan, dry_run=False, log=lambda *_: None)

            self.assertIsNone(res["halted"])
            runner_health_fsyncs = total_fsyncs - intent_fsyncs
            self.assertLess(runner_health_fsyncs, 100)
            self.assertEqual(intent_fsyncs, len(plan["body"]["operations"]))

            ops_log = [r for r in util.read_jsonl(paths["operations"]) if r.get("plan_hash") == plan["plan_hash"]]
            self.assertEqual(len(ops_log), len(plan["body"]["operations"]))
            journal = util.read_jsonl(paths["journal"] / f"{plan['plan_hash']}.jsonl")
            started_ids = {r["op_id"] for r in journal if r["event"] == "started"}
            done_ids = {r["op_id"] for r in journal if r["event"] == "done"}
            expected_ids = {op["op_id"] for op in plan["body"]["operations"]}
            self.assertEqual(started_ids, expected_ids)
            self.assertEqual(done_ids, expected_ids)


if __name__ == "__main__":
    unittest.main()
