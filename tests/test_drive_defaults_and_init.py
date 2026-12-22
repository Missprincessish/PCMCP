"""Tests for bundled Drive defaults, `pcmcp drive init`, configurable browse roots, and neutral copy."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from pcmcp_swarm import config as config_mod
from pcmcp_swarm.drive import browse, tasks, trigger


REPO_ROOT = Path(__file__).resolve().parent.parent


class TestDriveDefaultsAndInit(unittest.TestCase):
    def test_config_defaults_point_to_user_space(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cfg = config_mod.defaults(base)
            d = cfg["drive"]
            self.assertEqual(Path(d["folder_map"]), base / "folder-map.json")
            self.assertEqual(Path(d["tasks_file"]), base / "text-tasks.json")
            roots = d["trigger"]["browse_roots"]
            self.assertEqual(set(roots.keys()), {"downloads", "documents", "icloud"})
            self.assertNotIn("rescue", roots)
            self.assertTrue(all("iCloud_Rescue" not in str(v) for v in roots.values()))

    def test_drive_init_creates_skips_and_forces(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cfg_path = base / "config.json"
            env = dict(os.environ, PCMCP_NO_REAL_REPORTS="1", PCMCP_CONFIG=str(cfg_path))

            r1 = subprocess.run(
                [sys.executable, "-m", "pcmcp_swarm", "drive", "init"],
                cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r1.returncode, 0, r1.stderr + r1.stdout)
            fm_path = base / "folder-map.json"
            tk_path = base / "text-tasks.json"
            self.assertTrue(fm_path.exists())
            self.assertTrue(tk_path.exists())
            fm_data = json.loads(fm_path.read_text(encoding="utf-8"))
            self.assertEqual(fm_data["schema"], "pcmcp.folder_map")
            self.assertEqual(fm_data["never_move_rules"], [])

            # Modify files and verify init without --force does not overwrite
            fm_path.write_text('{"custom": true}\n', encoding="utf-8")
            tk_path.write_text('{"tasks": []}\n', encoding="utf-8")
            r2 = subprocess.run(
                [sys.executable, "-m", "pcmcp_swarm", "drive", "init"],
                cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)
            self.assertIn("skipped", r2.stdout)
            self.assertEqual(json.loads(fm_path.read_text(encoding="utf-8")), {"custom": True})
            self.assertEqual(json.loads(tk_path.read_text(encoding="utf-8")), {"tasks": []})

            # --force overwrites existing files
            r3 = subprocess.run(
                [sys.executable, "-m", "pcmcp_swarm", "drive", "init", "--force"],
                cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r3.returncode, 0, r3.stderr + r3.stdout)
            self.assertIn("created:", r3.stdout)
            self.assertEqual(json.loads(fm_path.read_text(encoding="utf-8"))["schema"], "pcmcp.folder_map")
            self.assertIn("uptime", tasks.load(tk_path)["tasks"])

    def test_plan_folders_before_init_prints_recovery_message(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cfg_path = base / "config.json"
            env = dict(os.environ, PCMCP_NO_REAL_REPORTS="1", PCMCP_CONFIG=str(cfg_path))
            r = subprocess.run(
                [sys.executable, "-m", "pcmcp_swarm", "drive", "plan", "folders", "--name", "PCMCP_TEST"],
                cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False,
            )
            combined = r.stdout + r.stderr
            self.assertNotEqual(r.returncode, 0)
            self.assertNotIn("Traceback", combined)
            self.assertIn("folder map missing", combined)
            self.assertIn("pcmcp drive init", combined)

    def test_tasks_load_fallback_and_override_validation(self):
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "nonexistent-text-tasks.json"
            loaded = tasks.load(missing)
            self.assertEqual(loaded["problems"], [])
            self.assertIn("uptime", loaded["tasks"])
            self.assertEqual(loaded["tasks"]["uptime"]["argv"], ["/usr/bin/uptime"])

            # Custom tasks file: valid task allowed, unsafe write program rejected
            custom = Path(td) / "custom-tasks.json"
            custom.write_text(json.dumps({
                "schema": "pcmcp.text_tasks",
                "schema_version": 1,
                "tasks": [
                    {"name": "up", "argv": ["/usr/bin/uptime"], "timeout": 10},
                    {"name": "bad_rm", "argv": ["/bin/rm", "-rf", "/"], "timeout": 10},
                ],
            }), encoding="utf-8")
            loaded_custom = tasks.load(custom)
            self.assertIn("up", loaded_custom["tasks"])
            self.assertNotIn("bad_rm", loaded_custom["tasks"])
            self.assertEqual(len(loaded_custom["problems"]), 1)

    def test_browse_default_and_configured_roots(self):
        self.assertEqual(set(browse.ROOTS.keys()), {"downloads", "documents", "icloud"})
        self.assertNotIn("rescue", browse.ROOTS)
        with tempfile.TemporaryDirectory() as td:
            custom_dir = Path(td) / "workspace"
            custom_dir.mkdir()
            (custom_dir / "note.txt").write_text("hello", encoding="utf-8")
            out = Path(td) / "browse.txt"
            roots = browse.load_roots({"work": str(custom_dir)})
            msg = browse.run("help", out, roots=roots)
            self.assertIn("work", msg)
            self.assertNotIn("rescue", msg)
            self.assertNotIn("iCloud_Rescue", msg)
            listing_msg = browse.run("work", out, roots=roots)
            self.assertIn("1 files", listing_msg)
            self.assertIn("note.txt", out.read_text(encoding="utf-8"))

    def test_trigger_task_uptime_and_browse_help_on_clean_install(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            db = base / "chat.db"
            con = sqlite3.connect(db)
            con.executescript(
                "CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);"
                "CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, service_name TEXT);"
                "CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER);"
                "CREATE TABLE message (ROWID INTEGER PRIMARY KEY, text TEXT, attributedBody BLOB, is_from_me INTEGER, date INTEGER, handle_id INTEGER, service TEXT);"
                "INSERT INTO handle VALUES (1, '+15550001111');"
                "INSERT INTO chat VALUES (1, 'iMessage');"
            )
            con.commit()

            cfg_path = base / "config.json"
            cfg_path.write_text(json.dumps({
                "data_dir": str(base / "data"),
                "drive": {
                    "trigger": {
                        "chat_db": str(db),
                        "code_hash_file": str(base / "code.sha256"),
                        "state_file": str(base / "state.json"),
                        "allowed_senders": ["+15550001111"],
                        "reply": "file",
                        "reply_file": str(base / "replies.jsonl"),
                        "requests_dir": str(base / "requests"),
                    }
                },
            }), encoding="utf-8")
            cfg = config_mod.load(str(cfg_path))
            d = cfg["drive"]
            t = trigger.tcfg(cfg)
            code = trigger.setup(t)
            w = trigger.Watcher(cfg, d, t, base / "triggers.jsonl")
            w.start_mark()

            now_ns = int((time.time() - trigger.APPLE_EPOCH) * 1e9)
            for body in (f"{code} task uptime", f"{code} browse help"):
                cur = con.execute(
                    "INSERT INTO message (text, attributedBody, is_from_me, date, handle_id, service) VALUES (?,?,?,?,?,?)",
                    (body, None, 0, now_ns, 1, "iMessage"),
                )
                con.execute("INSERT INTO chat_message_join (chat_id, message_id) VALUES (1, ?)", (cur.lastrowid,))
            con.commit()
            con.close()

            results = w.poll_once()
            self.assertEqual(len(results), 2)
            self.assertTrue(results[0]["acted"])
            self.assertEqual(results[0]["command"], "task")
            self.assertEqual(results[0]["exit"], 0)
            self.assertTrue(results[1]["acted"])
            self.assertEqual(results[1]["command"], "browse")

            replies = [json.loads(line) for line in (base / "replies.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertTrue(any("PCMCP task uptime" in r["text"] for r in replies))
            browse_reply = next(r["text"] for r in replies if "PCMCP browse aliases:" in r["text"])
            self.assertIn("downloads", browse_reply)
            self.assertIn("documents", browse_reply)
            self.assertIn("icloud", browse_reply)
            self.assertNotIn("rescue", browse_reply)
            self.assertNotIn("iCloud_Rescue_2026-11-06", browse_reply)

    def test_no_personal_names_in_drive_runtime_modules(self):
        forbidden = re.compile(r"Angie|Instinct|Synomize|iCloud_Rescue_2026-11-06", re.I)
        drive_dir = REPO_ROOT / "pcmcp_swarm" / "drive"
        # Runtime modules + bundled defaults (excluding test-only selftest/fake fixtures)
        runtime_files = [
            p for p in drive_dir.rglob("*")
            if p.is_file() and p.suffix in {".py", ".json"} and p.name not in {"selftest.py", "fake.py"}
        ]
        self.assertGreater(len(runtime_files), 5)
        hits = []
        for p in runtime_files:
            text = p.read_text(encoding="utf-8")
            for idx, line in enumerate(text.splitlines(), 1):
                if forbidden.search(line):
                    hits.append(f"{p.relative_to(REPO_ROOT)}:{idx}: {line.strip()}")
        self.assertEqual(hits, [], "Found personal/private strings in runtime drive files:\n" + "\n".join(hits))


if __name__ == "__main__":
    unittest.main()
