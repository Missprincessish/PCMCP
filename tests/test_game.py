"""Game layer tests: XP comes only from real configured accomplishments, never from presets,
invented scales, stale readings or first healthy readings."""
import json
import math
import threading
import unittest
from datetime import datetime, timedelta, timezone

from pcmcp_swarm.analytics import game
from pcmcp_swarm.analytics.store import Store

NOW = datetime.now(timezone.utc)
FRESH = NOW.strftime("%Y-%m-%dT%H:%M:%S+0000")
OLD = "2000-01-01T00:00:00+0000"
GB = 1024**3


def sample(conn, metric, value, ts=FRESH):
    return {"connection": conn, "source": "test", "metric": metric, "value": value,
            "unit": "", "kind": "gauge", "ts": ts, "dims": {}}


class GameCase(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.TemporaryDirectory()
        from pathlib import Path
        self.paths = {"analytics": Path(self.dir.name)}
        self.cfgfile = self.dir.name + "/game_config.json"
        self.statefile = self.dir.name + "/game_state.json"
        self.store = Store(self.dir.name + "/store.db")

    def tearDown(self):
        self.store.close()
        self.dir.cleanup()

    def add(self, *samples):
        self.store.add(list(samples))

    def rule(self, rid="r1", comparison="above", threshold=5, field="value",
             source="c1", entity="cpu.load_1m", enabled=True):
        return {"id": rid, "source": source, "entity": entity, "comparison": comparison,
                "field": field, "threshold": threshold, "action": "none", "enabled": enabled}

    def cfg(self, **kw):
        base = {"xp_per_level": 500, "quest_rewards": {"r1": 120}, "streak_goal_days": 7,
                "boss_targets": {}, "achievements": [], "health_cpu_load_max": None}
        base.update(kw)
        game.save_config(self.paths, base)

    def compute(self):
        return game.compute(self.paths, self.store, [self.rule()], now=NOW)

    def quest(self, g):
        return [q for q in g["quests"] if q["id"] == "r1"][0]

    def test_defaults_are_unset(self):
        g = game.compute(self.paths, self.store, [self.rule()], now=NOW)
        self.assertIsNone(g["config"]["xp_per_level"])
        self.assertEqual(g["quests"][0]["reward_xp"], None)   # reward unset: shown as not set, never a preset number
        self.assertIsNone(g["level"])                        # level unavailable until she sets XP per level
        self.assertEqual(g["xp"], 0)
        self.assertTrue(all(not b.get("configured") for b in g["bosses"]))
        self.assertIsNone(g["character_health"]["pct"])

    def test_quest_completion_needs_real_alerting_to_resolved_transition(self):
        self.cfg()
        # First healthy reading: watching, NOT completed, no XP (fixes: satisfied reading auto-completed)
        self.add(sample("c1", "cpu.load_1m", 3))
        g = self.compute()
        self.assertFalse(self.quest(g)["completed"])
        self.assertTrue(self.quest(g)["status"].startswith("watching"))
        self.assertEqual(g["xp"], 0)
        # Reading crosses into alerting: still not completed
        self.add(sample("c1", "cpu.load_1m", 9, (NOW + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = self.compute()
        self.assertTrue(self.quest(g)["alerting"])
        self.assertFalse(self.quest(g)["completed"])
        self.assertEqual(g["xp"], 0)
        # Resolves back inside threshold on a fresh reading: completed, reward paid once
        self.add(sample("c1", "cpu.load_1m", 2, (NOW + timedelta(seconds=2)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = self.compute()
        self.assertTrue(self.quest(g)["completed"])
        self.assertEqual(g["xp"], 120)
        g = self.compute()
        self.assertEqual(g["xp"], 120)                       # recompute does not double-pay

    def test_quest_binds_to_exact_connection_metric_field(self):
        self.cfg()
        # A memory reading must not satisfy a CPU rule even if it crosses the threshold
        self.add(sample("c1", "memory.used_bytes", 1))
        g = self.compute()
        self.assertEqual(self.quest(g)["status"], "no reading yet")
        # The same metric on the WRONG connection must not bind either
        self.add(sample("c2", "cpu.load_1m", 1))
        g = self.compute()
        self.assertEqual(self.quest(g)["status"], "no reading yet")
        # Right connection + metric binds
        self.add(sample("c1", "cpu.load_1m", 1))
        g = self.compute()
        self.assertEqual(self.quest(g)["current"], 1)

    def test_stale_reading_cannot_complete(self):
        self.cfg()
        self.add(sample("c1", "cpu.load_1m", 3, ts=OLD))     # year-2000 sample
        g = self.compute()
        self.assertEqual(self.quest(g)["status"], "stale reading")
        self.assertFalse(self.quest(g)["completed"])
        self.assertEqual(g["xp"], 0)
        self.assertIsNone(self.quest(g)["current"])

    def test_disabled_rule_cannot_complete(self):
        self.cfg()
        self.add(sample("c1", "cpu.load_1m", 3))
        g = game.compute(self.paths, self.store, [self.rule(enabled=False)], now=NOW)
        self.assertEqual(self.quest(g)["status"], "rule paused")
        self.assertEqual(g["xp"], 0)

    def test_pct_change_needs_two_readings_and_real_change(self):
        self.cfg()
        rules = [self.rule(comparison="pct_change_gte", threshold=50)]
        self.add(sample("c1", "cpu.load_1m", 100))
        g = game.compute(self.paths, self.store, rules, now=NOW)
        self.assertEqual(self.quest(g)["status"], "needs two readings")
        self.assertIsNone(self.quest(g)["alerting"])
        # second reading +30%: below 50, not alerting
        self.add(sample("c1", "cpu.load_1m", 130, (NOW + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = game.compute(self.paths, self.store, rules, now=NOW)
        self.assertEqual(self.quest(g)["alerting"], False)
        # third reading +100%: alerting
        self.add(sample("c1", "cpu.load_1m", 260, (NOW + timedelta(seconds=2)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = game.compute(self.paths, self.store, rules, now=NOW)
        self.assertTrue(self.quest(g)["alerting"])

    def test_level_from_configured_xp(self):
        self.cfg()
        self.add(sample("c1", "cpu.load_1m", 9, FRESH))
        self.compute()                                       # alert seen
        self.add(sample("c1", "cpu.load_1m", 1, (NOW + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = self.compute()                                   # resolves: +120 XP
        self.assertEqual(g["level"]["level"], 1)
        self.assertEqual(g["level"]["progress_pct"], 24.0)

    def test_achievement_stable_id_duplicate_rejected_and_edit_resets(self):
        a = {"name": "Disk master", "metric": "storage.free_bytes", "threshold": 100, "direction": "min", "reward_xp": 50, "connection": "c1"}
        with self.assertRaises(ValueError):
            game.validate_config({"achievements": [a, dict(a)]})
        cfg = game.validate_config({"achievements": [a]})
        self.assertTrue(cfg["achievements"][0]["id"])        # server-assigned stable id bound to criteria
        self.cfg(achievements=[a])
        self.add(sample("c1", "storage.free_bytes", 150))
        g = self.compute()
        self.assertTrue(g["achievements"][0]["achieved"])
        self.assertEqual(g["xp"], 50)
        # Editing the criteria yields a NEW id; the old earned state must not carry over
        a2 = dict(a, threshold=200)
        self.cfg(achievements=[a2])
        g = self.compute()
        self.assertNotEqual(g["achievements"][0]["id"], cfg["achievements"][0]["id"])
        self.assertFalse(g["achievements"][0]["achieved"])

    def test_boss_baseline_health_and_real_defeat(self):
        spec = {"metric": "storage.free_bytes", "target": 8 * GB, "direction": "min", "connection": "c1"}
        self.cfg(boss_targets={"Memory Hydra": spec})
        self.add(sample("c1", "storage.free_bytes", 1 * GB))
        g = self.compute()
        boss = [b for b in g["bosses"] if b["name"] == "Memory Hydra"][0]
        self.assertEqual(boss["health_pct"], 100)            # hurting at baseline: full health
        self.assertFalse(boss["defeated"])
        self.add(sample("c1", "storage.free_bytes", int(4.5 * GB), (NOW + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = self.compute()
        boss = [b for b in g["bosses"] if b["name"] == "Memory Hydra"][0]
        self.assertAlmostEqual(boss["health_pct"], 50)
        self.add(sample("c1", "storage.free_bytes", 9 * GB, (NOW + timedelta(seconds=2)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = self.compute()
        boss = [b for b in g["bosses"] if b["name"] == "Memory Hydra"][0]
        self.assertTrue(boss["defeated"])
        # Defeat stays recorded even if the reading worsens again
        self.add(sample("c1", "storage.free_bytes", 1 * GB, (NOW + timedelta(seconds=3)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = self.compute()
        self.assertTrue([b for b in g["bosses"] if b["name"] == "Memory Hydra"][0]["defeated"])

    def test_boss_initially_good_is_not_a_defeat(self):
        spec = {"metric": "storage.free_bytes", "target": 8 * GB, "direction": "min", "connection": "c1"}
        self.cfg(boss_targets={"Memory Hydra": spec})
        self.add(sample("c1", "storage.free_bytes", 9 * GB))  # already above target at baseline
        g = self.compute()
        boss = [b for b in g["bosses"] if b["name"] == "Memory Hydra"][0]
        self.assertTrue(boss["met_at_baseline"])
        self.assertFalse(boss["defeated"])                    # fixes: defeated=True with health 100
        self.assertIsNone(boss["health_pct"])

    def test_boss_baseline_keyed_by_spec_not_name(self):
        spec = {"metric": "storage.free_bytes", "target": 8 * GB, "direction": "min", "connection": "c1"}
        self.cfg(boss_targets={"Memory Hydra": spec})
        self.add(sample("c1", "storage.free_bytes", 1 * GB))
        g = self.compute()
                # Change the target: a NEW baseline is taken, the old one is not reused
        spec2 = dict(spec, target=9 * GB)
        self.cfg(boss_targets={"Memory Hydra": spec2})
        self.add(sample("c1", "storage.free_bytes", 2 * GB, (NOW + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = self.compute()
        boss = [b for b in g["bosses"] if b["name"] == "Memory Hydra"][0]
        self.assertEqual(boss["baseline"], 2 * GB)

    def test_boss_requires_connection(self):
        with self.assertRaises(ValueError):
            game.validate_config({"boss_targets": {"Memory Hydra": {"metric": "m", "target": 1, "direction": "max"}}})

    def test_character_health_needs_her_scale(self):
        self.add(sample("local-system", "cpu.load_1m", 1))
        g = game.compute(self.paths, self.store, [self.rule()], now=NOW)
        self.assertIsNone(g["character_health"]["pct"])      # no invented 0-4 scale
        self.assertFalse(g["character_health"]["scale_set"])
        self.cfg(health_cpu_load_max=4)
        g = self.compute()
        self.assertEqual(g["character_health"]["pct"], 75)

    def test_storage_goblin_example_is_locked_preset_only(self):
        g = self.compute()
        self.assertEqual(g["storage_goblin"]["xp"], 250)
        self.assertTrue(g["storage_goblin"]["locked"])

    def test_rule_on_other_field_cannot_complete_from_metric_readings(self):
        self.cfg()
        self.add(sample("c1", "cpu.load_1m", 9))
        g = game.compute(self.paths, self.store, [self.rule(field="cpu")], now=NOW)
        self.assertEqual(self.quest(g)["status"], "cannot read this field from metric readings")
        self.assertFalse(self.quest(g)["completed"])

    def test_rule_edit_does_not_inherit_earlier_alert(self):
        self.cfg()
        self.add(sample("c1", "cpu.load_1m", 9))
        self.compute()                                        # alert seen under threshold 5
        self.add(sample("c1", "cpu.load_1m", 8, (NOW + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = game.compute(self.paths, self.store, [self.rule(threshold=20)], now=NOW)   # rule edited: new spec
        self.assertFalse(self.quest(g)["completed"])
        self.assertEqual(g["xp"], 0)

    def test_validation_rejects_bad_numbers_and_types(self):
        for bad in (float("nan"), float("inf"), -1, "500", True):
            with self.assertRaises(ValueError, msg=f"xp_per_level={bad!r}"):
                game.validate_config({"xp_per_level": bad})
        with self.assertRaises(ValueError):
            game.validate_config({"quest_rewards": {"r1": -5}})
        with self.assertRaises(ValueError):
            game.validate_config({"quest_rewards": {"r1": float("nan")}})
        with self.assertRaises(ValueError):
            game.validate_config({"achievements": {"not": "a list"}})
        with self.assertRaises(ValueError):
            game.validate_config({"boss_targets": ["not", "a", "dict"]})
        with self.assertRaises(ValueError):
            game.validate_config({"achievements": [{"name": "", "metric": "m", "threshold": 1, "direction": "min", "reward_xp": 1, "connection": "c1"}]})
        # A rejected config must never reach the file (NaN previously wrote NaN and 500'd GET /v1/game)
        with self.assertRaises(ValueError):
            game.save_config(self.paths, {"xp_per_level": float("nan")})
        import os
        self.assertFalse(os.path.exists(self.cfgfile))

    def test_state_and_config_writes_are_atomic(self):
        import os
        self.cfg()
        self.add(sample("c1", "cpu.load_1m", 3))
        self.compute()
        self.assertFalse(os.path.exists(self.statefile + ".tmp"))
        with open(self.cfgfile, encoding="utf-8") as f:
            cfg = json.load(f)                                  # always valid JSON, never torn
        self.assertEqual(cfg["xp_per_level"], 500)

    def test_concurrent_computes_never_corrupt_or_double_pay(self):
        self.cfg()
        self.add(sample("c1", "cpu.load_1m", 9, FRESH))
        self.compute()
        self.add(sample("c1", "cpu.load_1m", 1, (NOW + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        errors = []

        def work():
            try:
                st = Store(self.dir.name + "/store.db")
                for _ in range(20):
                    game.compute(self.paths, st, [self.rule()], now=NOW)
            except Exception as e:  # noqa: BLE001
                errors.append(e)
        threads = [threading.Thread(target=work) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        g = self.compute()
        self.assertEqual(g["xp"], 120)                        # exactly one completion recorded
        with open(self.statefile, encoding="utf-8") as f:
            json.load(f)

if __name__ == "__main__":
    unittest.main()

class SharedComparisonCase(unittest.TestCase):
    def test_game_uses_the_core_comparison_not_a_second_engine(self):
        from pcmcp_swarm.analytics import core
        self.assertIs(game.threshold_alerting, core.threshold_alerting)
        f = core.threshold_alerting
        self.assertTrue(f("above", "value", 5, None, {"value": 6}))
        self.assertFalse(f("above", "value", 5, None, {"value": 5}))
        self.assertTrue(f("below", "value", 5, None, {"value": 4}))
        self.assertIsNone(f("pct_change_gte", "value", 50, None, {"value": 4}))      # no previous reading
        self.assertIsNone(f("pct_change_gte", "value", 50, {"value": 0}, {"value": 4}))  # zero base
        self.assertTrue(f("pct_change_gte", "value", 50, {"value": 100}, {"value": 160}))
        self.assertIsNone(f("above", "value", 5, None, {"value": True}))             # bool is not a reading

    def test_rule_firing_still_crossing_only(self):
        from pcmcp_swarm.analytics.core import Core
        import inspect
        self.assertIn("threshold_alerting", inspect.getsource(Core._fires))

class Increment12Case(GameCase):
    """Reviewer items A-H."""

    def test_A_null_containers_and_bad_types_rejected_never_saved(self):
        import os
        for bad in ({"boss_targets": None}, {"quest_rewards": None}, {"achievements": None},
                    {"achievements": {}}, {"achievements": False}, {"achievements": 0},
                    {"streak_goal_days": 1.5}, {"health_connection": 5}):
            with self.assertRaises(ValueError, msg=repr(bad)):
                game.save_config(self.paths, bad)
        self.assertFalse(os.path.exists(self.cfgfile))      # nothing poisonous persisted
        g = self.compute()                                   # GET still fine
        self.assertEqual(g["xp"], 0)

    def test_B_wildcard_rule_tracks_transition_per_stream(self):
        self.cfg()
        wild = self.rule(source="*", entity="cpu.load_1m")
        self.add(sample("c", "cpu.load_1m", 2), sample("d", "cpu.load_1m", 2))
        game.compute(self.paths, self.store, [wild], now=NOW)      # arm
        self.add(sample("c", "cpu.load_1m", 9, (NOW + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = game.compute(self.paths, self.store, [wild], now=NOW)
        self.assertTrue(self.quest(g)["alerting"])
        # d goes healthy: c's alert is NOT resolved, no completion, no XP
        self.add(sample("d", "cpu.load_1m", 1, (NOW + timedelta(seconds=2)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = game.compute(self.paths, self.store, [wild], now=NOW)
        self.assertFalse(self.quest(g)["completed"])
        self.assertEqual(g["xp"], 0)
        # c itself recovers: now it completes
        self.add(sample("c", "cpu.load_1m", 1, (NOW + timedelta(seconds=3)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = game.compute(self.paths, self.store, [wild], now=NOW)
        self.assertTrue(self.quest(g)["completed"])
        self.assertEqual(g["xp"], 120)

    def test_B_entity_matching_agrees_with_core_fnmatch(self):
        import fnmatch
        cases = [("cpu.load_1m", "cpu.load_1m"), ("cpu.*", "cpu.load_1m[a=1]"), ("*", "anything[x]"),
                 ("cpu.load_1m[a=1]", "cpu.load_1m[a=1]"), ("cpu.load_1m[a=1]", "cpu.load_1m1"),
                 ("mem?", "mem1"), ("mem?", "memory")]
        for pattern, entity in cases:
            self.assertEqual(game._entity_match(pattern, entity), fnmatch.fnmatchcase(entity, pattern),
                             msg=f"{pattern} vs {entity}")

    def test_C_paused_rule_never_arms(self):
        self.cfg()
        self.add(sample("c1", "cpu.load_1m", 9))
        game.compute(self.paths, self.store, [self.rule(enabled=False)], now=NOW)   # alert reading while paused
        self.add(sample("c1", "cpu.load_1m", 1, (NOW + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = game.compute(self.paths, self.store, [self.rule()], now=NOW)            # re-enable on healthy reading
        self.assertFalse(self.quest(g)["completed"])                               # the paused alert must not pay
        self.assertEqual(g["xp"], 0)

    def test_D_editing_rule_definition_starts_a_new_quest(self):
        self.cfg()
        self.add(sample("c1", "cpu.load_1m", 9, FRESH))
        self.compute()
        self.add(sample("c1", "cpu.load_1m", 1, (NOW + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = self.compute()
        self.assertTrue(self.quest(g)["completed"])
        self.assertEqual(g["xp"], 120)
        # same rule id, new threshold: the old completion stays recorded, the new quest starts uncompleted
        g = game.compute(self.paths, self.store, [self.rule(threshold=20)], now=NOW)
        self.assertFalse(self.quest(g)["completed"])
        self.assertEqual(g["xp"], 120)      # prior XP honestly kept under the current reward

    def test_E_reward_change_keeps_earned_achievement(self):
        a = {"name": "Disk master", "metric": "storage.free_bytes", "threshold": 100, "direction": "min", "reward_xp": 50, "connection": "c1"}
        self.cfg(achievements=[a])
        self.add(sample("c1", "storage.free_bytes", 150))
        g = self.compute()
        self.assertTrue(g["achievements"][0]["achieved"])
        self.assertEqual(g["xp"], 50)
        self.cfg(achievements=[dict(a, reward_xp=80)])
        g = self.compute()
        self.assertTrue(g["achievements"][0]["achieved"])   # same identity: reward is not part of it
        self.assertEqual(g["xp"], 80)                        # current reward applies to the recorded accomplishment

    def test_E_id_hash_normalizes_numbers(self):
        a = {"name": "X", "metric": "m", "threshold": 100, "direction": "min", "reward_xp": 5, "connection": "c1"}
        b = dict(a, threshold=100.0)
        self.assertEqual(game.validate_config({"achievements": [a]})["achievements"][0]["id"],
                         game.validate_config({"achievements": [b]})["achievements"][0]["id"])

    def test_F_boss_pinned_to_one_dimension_stream(self):
        spec = {"metric": "daily.bytes", "target": 5, "direction": "max", "connection": "c1"}
        self.cfg(boss_targets={"Memory Hydra": spec})
        d1 = sample("c1", "daily.bytes", 10); d1["dims"] = {"day": "2026-11-28"}
        d2 = sample("c1", "daily.bytes", 20, (NOW + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S+0000")); d2["dims"] = {"day": "2026-11-29"}
        self.add(d1, d2)
        g = self.compute()
        boss = [b for b in g["bosses"] if b["name"] == "Memory Hydra"][0]
        self.assertEqual(boss["baseline"], 20)               # pinned to the stream the baseline came from
        d3 = sample("c1", "daily.bytes", 4, (NOW + timedelta(seconds=2)).strftime("%Y-%m-%dT%H:%M:%S+0000")); d3["dims"] = {"day": "2026-11-28"}
        self.add(d3)
        g = self.compute()
        boss = [b for b in g["bosses"] if b["name"] == "Memory Hydra"][0]
        self.assertEqual(boss["current"], 20)                # day-28 movement does not move this boss
        self.assertFalse(boss["defeated"])

    def test_G_health_binds_to_selected_or_auto_connection(self):
        self.add(sample("local-system", "cpu.load_1m", 1), sample("other-box", "cpu.load_1m", 3))
        self.cfg(health_cpu_load_max=4, health_connection="other-box")
        g = game.compute(self.paths, self.store, [self.rule()], now=NOW)
        self.assertEqual(g["character_health"]["pct"], 25)
        self.assertEqual(g["character_health"]["connection"], "other-box")
        self.cfg(health_cpu_load_max=4)                       # auto: a fresh cpu.load_1m source, not a hardcoded id
        g = game.compute(self.paths, self.store, [self.rule()], now=NOW)
        self.assertIn(g["character_health"]["connection"], ("local-system", "other-box"))
        self.assertIsNotNone(g["character_health"]["pct"])


class Increment13Case(GameCase):
    """Reviewer items 1-6."""

    def test_1_pause_resume_excludes_paused_interval_and_rearms(self):
        self.cfg()
        self.add(sample("c1", "cpu.load_1m", 1))
        self.compute()                                        # armed, healthy
        game.compute(self.paths, self.store, [self.rule(enabled=False)], now=NOW)   # pause
        self.add(sample("c1", "cpu.load_1m", 9, (NOW + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        game.compute(self.paths, self.store, [self.rule(enabled=False)], now=NOW)   # alert while paused
        self.add(sample("c1", "cpu.load_1m", 1, (NOW + timedelta(seconds=2)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = self.compute()                                    # resume on healthy: paused alert must not pay
        self.assertFalse(self.quest(g)["completed"])
        self.assertEqual(g["xp"], 0)
        # a REAL new alert after resume, then resolution: completes
        self.add(sample("c1", "cpu.load_1m", 9, (NOW + timedelta(seconds=3)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = self.compute()
        self.assertTrue(self.quest(g)["alerting"])
        self.add(sample("c1", "cpu.load_1m", 1, (NOW + timedelta(seconds=4)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = self.compute()
        self.assertTrue(self.quest(g)["completed"])
        self.assertEqual(g["xp"], 120)

    def test_2_stale_alert_never_arms(self):
        self.cfg()
        old_alert = (NOW - timedelta(hours=25)).strftime("%Y-%m-%dT%H:%M:%S+0000")
        self.add(sample("c1", "cpu.load_1m", 9, old_alert))   # 25h old: stale
        g = self.compute()
        self.assertEqual(self.quest(g)["status"], "stale reading")
        self.add(sample("c1", "cpu.load_1m", 1, FRESH))       # fresh healthy afterwards
        g = self.compute()
        self.assertFalse(self.quest(g)["completed"])          # the stale alert must not pay
        self.assertEqual(g["xp"], 0)

    def test_3_field_edit_starts_new_quest_and_hash_normalizes_threshold(self):
        self.cfg()
        self.add(sample("c1", "cpu.load_1m", 9, FRESH))
        self.compute()
        self.add(sample("c1", "cpu.load_1m", 1, (NOW + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S+0000")))
        g = self.compute()
        self.assertTrue(self.quest(g)["completed"])
        # field edit: new quest, old XP kept recorded
        g = game.compute(self.paths, self.store, [self.rule(field="cpu")], now=NOW)
        self.assertFalse(self.quest(g)["completed"])
        self.assertEqual(g["xp"], 120)
        # threshold 5 vs 5.0 is the SAME quest (normalized)
        g = game.compute(self.paths, self.store, [self.rule(threshold=5.0)], now=NOW)
        self.assertTrue(self.quest(g)["completed"])

    def test_4_quest_card_data_is_per_stream(self):
        self.cfg()
        wild = self.rule(source="*")
        self.add(sample("c", "cpu.load_1m", 9), sample("d", "cpu.load_1m", 1))
        g = game.compute(self.paths, self.store, [wild], now=NOW)
        qq = self.quest(g)
        self.assertEqual(qq["stream_count"], 2)
        self.assertIsNone(qq["current"])                      # never one scalar mixed with aggregate status
        by = {s["connection"]: s for s in qq["streams"]}
        self.assertTrue(by["c"]["alerting"])
        self.assertFalse(by["d"]["alerting"])

    def test_6_boss_reports_pinned_dims(self):
        spec = {"metric": "daily.bytes", "target": 5, "direction": "max", "connection": "c1"}
        self.cfg(boss_targets={"Memory Hydra": spec})
        d = sample("c1", "daily.bytes", 20); d["dims"] = {"day": "2026-11-29"}
        self.add(d)
        g = self.compute()
        boss = [b for b in g["bosses"] if b["name"] == "Memory Hydra"][0]
        self.assertEqual(boss["dims"], {"day": "2026-11-29"})



class GameApiCase(unittest.TestCase):
    def setUp(self):
        import os, tempfile
        from pathlib import Path
        from pcmcp_swarm import config as config_mod
        from pcmcp_swarm.analytics import api
        from pcmcp_swarm.analytics.engine import Engine
        self.api = api
        self.tmp = Path(tempfile.mkdtemp()); (self.tmp / "data").mkdir()
        self.cfg = {"data_dir": str(self.tmp / "data"), "analytics": {"retention_days": 90}}
        self.paths = config_mod.data_paths(self.cfg); self.paths["analytics"].mkdir(parents=True, exist_ok=True)

        class Srv:
            def __init__(s, cfg, paths): s.cfg, s.paths, s.allow_manage = cfg, paths, True
            def engine(s): return Engine(s.cfg, s.paths)
        self.srv = Srv(self.cfg, self.paths)

    def post(self, body):
        return self.api.route(self.srv, "POST", "/v1/game/config", {}, body, {"manage": True})

    def get(self):
        return self.api.route(self.srv, "GET", "/v1/game", {}, None, {"manage": True})

    def test_nan_infinity_negative_and_types_are_400_and_get_still_works(self):
        for bad in ({"xp_per_level": float("nan")}, {"xp_per_level": float("inf")}, {"xp_per_level": -5},
                    {"quest_rewards": {"r": -1}}, {"quest_rewards": []}, {"achievements": "x"},
                    {"boss_targets": []}, [1, 2], "text"):
            with self.assertRaises(self.api.ApiError, msg=repr(bad)) as e:
                self.post(bad)
            self.assertEqual(e.exception.status, 400)
        st, g = self.get()
        self.assertEqual(st, 200)
        json.dumps(g, allow_nan=False)                  # response is strict JSON: no NaN anywhere


    def test_null_containers_400_and_get_never_500s(self):
        import json as _json
        for bad in ({"boss_targets": None}, {"quest_rewards": None}, {"achievements": None},
                    {"achievements": {}}, {"streak_goal_days": 1.5}):
            with self.assertRaises(self.api.ApiError, msg=repr(bad)) as e:
                self.post(bad)
            self.assertEqual(e.exception.status, 400)
        st, g = self.get()
        self.assertEqual(st, 200)
        _json.dumps(g, allow_nan=False)

    def test_config_post_concurrent_with_get_never_500s(self):
        import json as _json, threading
        self.post({"xp_per_level": 100})
        errors = []

        def poster():
            try:
                for i in range(15):
                    self.post({"xp_per_level": 100 + i})
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        def getter():
            try:
                for _ in range(30):
                    st, g = self.get()
                    assert st == 200
                    _json.dumps(g, allow_nan=False)
            except Exception as e:  # noqa: BLE001
                errors.append(e)
        ts = [threading.Thread(target=poster) for _ in range(2)] + [threading.Thread(target=getter) for _ in range(3)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errors, [])
        with open(str(self.paths["analytics"] / "game_config.json"), encoding="utf-8") as f:
            _json.load(f)                                     # never a torn write


    # ---- increment 14: exercised through the API/HTTP path, not fixtures ----
    def _insert(self, conn, metric, value, ts, dims="{}"):
        import sqlite3
        db = str(self.paths["analytics"] / "metrics.db")
        d = sqlite3.connect(db)
        d.execute("INSERT INTO samples(connection,source,metric,value,unit,kind,ts,dims) VALUES(?,?,?,?,?,?,?,?)",
                  (conn, "test", metric, value, "", "gauge", ts, dims))
        d.commit(); d.close()

    def _rule(self, rid, cmp_, threshold=None, source="c", entity="m.cpu", field="value"):
        body = {"id": rid, "source": source, "entity": entity, "comparison": cmp_, "field": field}
        if threshold is not None:
            body["threshold"] = threshold
        return self.api.route(self.srv, "POST", "/v1/rules", {}, body, {"manage": True})

    def _set_enabled(self, rid, en):
        import sqlite3, json as _json
        db = str(self.paths["analytics"] / "metrics.db")
        d = sqlite3.connect(db)
        spec = _json.loads(d.execute("SELECT spec FROM rules WHERE id=?", (rid,)).fetchone()[0])
        spec["enabled"] = en
        d.execute("UPDATE rules SET spec=? WHERE id=?", (_json.dumps(spec), rid))
        d.commit(); d.close()

    def _ts(self, **kw):
        from datetime import datetime, timezone, timedelta
        return (datetime.now(timezone.utc) + timedelta(**kw)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    def test_1_event_rules_never_crash_game_and_mix_works(self):
        for cmp_ in ("changed", "added", "removed"):
            st, r = self._rule("ev-" + cmp_, cmp_)
            self.assertEqual(st, 201, msg=cmp_)
        st, r = self._rule("thr", "above", 5)
        self.assertEqual(st, 201)
        self._insert("c", "m.cpu", 9, self._ts())
        st, g = self.get()
        self.assertEqual(st, 200)                                # the regression: GET 500'd with event rules present
        json.dumps(g, allow_nan=False)
        by_id = {q["id"]: q for q in g["quests"]}
        for cmp_ in ("changed", "added", "removed"):
            self.assertFalse(by_id["ev-" + cmp_]["completable"])
            self.assertEqual(by_id["ev-" + cmp_]["status"], "event rule")
        self.assertTrue(by_id["thr"]["completable"])
        st, g = self.get()
        self.assertEqual(st, 200)                                # and again (live refresh path)

    def test_2_new_stream_never_replays_pre_arm_history(self):
        self._rule("wild", "above", 5, source="*", entity="w.cpu")
        self.post({"quest_rewards": {"wild": 40}})
        self._insert("c", "w.cpu", 1, self._ts(seconds=-30))
        st, g = self.get()                                       # arm quest on c
        # d appears with fresh-but-pre-discovery history: alert then healthy
        self._insert("d", "w.cpu", 9, self._ts(seconds=-10))
        self._insert("d", "w.cpu", 1, self._ts(seconds=-5))
        st, g = self.get()
        qq = [q for q in g["quests"] if q["id"] == "wild"][0]
        self.assertFalse(qq["completed"])
        self.assertEqual(g["xp"], 0)

    def test_3_pct_resume_uses_real_previous_reading(self):
        self._rule("pct", "pct_change_gte", 50, entity="p.cpu")
        self.post({"quest_rewards": {"pct": 40}})
        self._insert("c", "p.cpu", 100, self._ts(seconds=-30))
        st, g = self.get()                                       # arm
        self._set_enabled("pct", False)
        self._insert("c", "p.cpu", 200, self._ts(seconds=-20))   # +100% while paused
        st, g = self.get()
        self._set_enabled("pct", True)
        st, g = self.get()                                       # resume: alert state via the REAL previous reading
        qq = [q for q in g["quests"] if q["id"] == "pct"][0]
        self.assertTrue(qq["alerting"])                          # 100 -> 200 is +100%: honestly alerting at resume
        self.assertEqual(qq["status"], "alerting now")
        self._insert("c", "p.cpu", 210, self._ts())              # +5%: genuinely resolved
        st, g = self.get()
        qq = [q for q in g["quests"] if q["id"] == "pct"][0]
        self.assertTrue(qq["completed"])
        self.assertEqual(g["xp"], 40)

    def test_4_streams_show_connection_and_entity(self):
        self._rule("wild", "above", 5, source="*", entity="w.cpu")
        self._insert("c", "w.cpu", 9, self._ts())
        self._insert("d", "w.cpu", 1, self._ts())
        st, g = self.get()
        qq = [q for q in g["quests"] if q["id"] == "wild"][0]
        self.assertEqual({(s["connection"], s["entity"]) for s in qq["streams"]},
                         {("c", "w.cpu"), ("d", "w.cpu")})
        self.assertIsNone(qq["current"])


    def test_valid_config_roundtrip_and_corrupt_file_ignored(self):
        st, g = self.post({"xp_per_level": 400})
        self.assertEqual(st, 200)
        self.assertEqual(g["config"]["xp_per_level"], 400)
        with open(str(self.paths["analytics"] / "game_config.json"), "w", encoding="utf-8") as f:
            f.write('{"xp_per_level": NaN}')
        st, g = self.get()
        self.assertEqual(st, 200)
        self.assertIsNone(g["config"]["xp_per_level"])
