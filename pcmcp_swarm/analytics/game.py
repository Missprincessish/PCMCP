"""SideQuest game layer (Angie's design, real-data only).

Truth rules:
  - XP and levels come only from accomplishments confirmed from real data: a quest completes on a
    recorded alerting-to-resolved transition of its bound rule (the same numeric comparison the
    rule engine uses, via core.threshold_alerting), a boss defeat on a real move from the recorded
    baseline to her target, an achievement on reaching her threshold.
  - Every quest is bound to the exact rule (source, entity/metric, field) - no name matching.
  - A reading older than FRESH_SECONDS is stale: it cannot satisfy, alert or complete anything.
  - Nothing is preset except the Storage Goblin example quest from Angie's spec (250 XP).
"""
import fnmatch
import hashlib
import json
import math
import os
import re
import threading
import uuid
from datetime import datetime, timezone

from ..util import parse_iso
from .core import threshold_alerting

ISO = "%Y-%m-%dT%H:%M:%S%z"
FRESH_SECONDS = 24 * 3600   # a sample older than this is stale and cannot satisfy, alert or complete a quest

state_lock = threading.RLock()   # one transaction boundary for save+compute (process-local: the server is single-process)
_STATE_LOCK = state_lock

STORAGE_GOBLIN_XP = 250   # her own example quest; the only preset number anywhere

BOSSES = {
    "Memory Hydra": {"problem": "Excessive memory consumption", "territory": "system"},
    "Duplicate Goblin": {"problem": "Duplicate files", "territory": "files"},
    "Build Destroyer": {"problem": "Repeated build failures", "territory": "developer"},
    "Budget Vampire": {"problem": "Inefficient advertising spend", "territory": "ads"},
    "Engagement Ghost": {"problem": "Declining audience engagement", "territory": "youtube"},
    "Agent Gremlin": {"problem": "Repeated AI agent failures", "territory": "ai"},
}

DEFAULT_CONFIG = {
    "xp_per_level": None,
    "quest_rewards": {},
    "streak_goal_days": None,
    "boss_targets": {},        # boss name -> {"connection","metric","target","direction":"min"|"max"}
    "achievements": [],        # {"name","connection","metric","threshold","reward_xp","direction":"min"|"max"}
    "health_cpu_load_max": None,   # CPU load at which her character health reads 0%; she sets it, no default
    "health_connection": None,     # which connector feeds the health bar; None = auto (first fresh cpu.load_1m)
}

_SLUG_BAD = re.compile(r"[^a-z0-9]+")


def _utcnow():
    return datetime.now(timezone.utc)


def _now_str():
    return _utcnow().strftime(ISO)


def _parse_ts(ts):
    try:
        dt = parse_iso(str(ts).replace("Z", "+0000"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _age_seconds(ts, now):
    dt = _parse_ts(ts)
    if dt is None or now is None:
        return None
    return (now - dt).total_seconds()


def _finite(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _num(cfg, key, label, minimum=None):
    v = cfg.get(key)
    if v is None:
        return
    if not _finite(v):
        raise ValueError(f"{label} must be a finite number")
    if minimum is not None and v < minimum:
        raise ValueError(f"{label} must be at least {minimum}")


def _cfg_path(paths):
    return str(paths["analytics"] / "game_config.json")


def _state_path(paths):
    return str(paths["analytics"] / "game_state.json")


def _atomic_write_json(path, obj):
    path = str(path)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp"   # unique: concurrent writers never share it
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(obj, indent=1) + "\n")
    os.replace(tmp, path)


def load_config(paths):
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if os.path.exists(_cfg_path(paths)):
        try:
            with open(_cfg_path(paths), encoding="utf-8") as f:
                loaded = json.load(f)
            cfg = validate_config(loaded)   # a hand-edited or old file with NaN/negatives is ignored, never served
        except (json.JSONDecodeError, OSError, ValueError):
            cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    return cfg


def save_config(paths, cfg):
    with _STATE_LOCK:                       # one transaction boundary with compute: no config/state mix mid-write
        cfg = validate_config(cfg)
        _atomic_write_json(_cfg_path(paths), cfg)


def _norm_num(x):
    f = float(x)
    return str(int(f)) if f == int(f) else repr(f)


def _achievement_id(a):
    """Identity = the criteria only. The reward is mutable and applies to the recorded accomplishment,
    so it is NOT part of the id. Numbers are normalized (1 and 1.0 hash the same)."""
    slug = _SLUG_BAD.sub("-", str(a.get("name", "")).strip().lower()).strip("-") or "achievement"
    spec = "|".join([str(a.get("connection")), str(a.get("metric")), _norm_num(a.get("threshold")), str(a.get("direction"))])
    return f"{slug}-{hashlib.sha256(spec.encode()).hexdigest()[:8]}"


def validate_config(cfg):
    """Raises ValueError on anything unusable - NaN/Infinity, negative rewards, wrong types, blanks."""
    if not isinstance(cfg, dict):
        raise ValueError("config must be an object")
    cfg = {**DEFAULT_CONFIG, **{k: v for k, v in cfg.items() if k in DEFAULT_CONFIG}}
    _num(cfg, "xp_per_level", "XP per level", 1)
    _num(cfg, "streak_goal_days", "Streak goal", 1)
    if cfg.get("streak_goal_days") is not None and float(cfg["streak_goal_days"]) != int(cfg["streak_goal_days"]):
        raise ValueError("streak_goal_days must be a whole number")
    _num(cfg, "health_cpu_load_max", "Character health scale", 0.01)
    if cfg.get("health_connection") is not None and not (isinstance(cfg.get("health_connection"), str) and cfg["health_connection"].strip()):
        raise ValueError("health_connection must be a connection id or omitted")
    for key in ("quest_rewards", "boss_targets", "achievements"):
        if cfg.get(key) is None:
            raise ValueError(f"{key} cannot be null: omit it or send the right type")
    if not isinstance(cfg["quest_rewards"], dict):
        raise ValueError("quest_rewards must be an object")
    for rid, xp in (cfg.get("quest_rewards") or {}).items():
        if not _finite(xp) or xp < 0:
            raise ValueError(f"quest reward for {rid} must be a non-negative number")
    if not isinstance(cfg["boss_targets"], dict):
        raise ValueError("boss_targets must be an object")
    for name, spec in (cfg.get("boss_targets") or {}).items():
        if name not in BOSSES:
            raise ValueError(f"unknown boss: {name}")
        if not isinstance(spec, dict):
            raise ValueError(f"boss target for {name} must be an object")
        for key in ("metric", "target", "direction", "connection"):
            if key not in spec or spec[key] in (None, ""):
                raise ValueError(f"boss target for {name} needs metric, connection, target and direction")
        if not _finite(spec["target"]):
            raise ValueError(f"boss target for {name} must be a finite number")
        if spec["direction"] not in ("min", "max"):
            raise ValueError(f"boss direction for {name} must be min or max")
    ach = cfg["achievements"]
    if not isinstance(ach, list):
        raise ValueError("achievements must be a list")
    out, names, ids = [], set(), set()
    for a in ach:
        if not isinstance(a, dict):
            raise ValueError("each achievement must be an object")
        name = str(a.get("name") or "").strip()
        if not name:
            raise ValueError("achievement needs a name")
        if name.casefold() in names:
            raise ValueError(f"duplicate achievement name: {name}")
        names.add(name.casefold())
        for key in ("connection", "metric", "threshold", "direction", "reward_xp"):
            if key not in a or a[key] in (None, ""):
                raise ValueError(f"achievement '{name}' needs connection, metric, threshold, direction and reward_xp")
        if not _finite(a["threshold"]):
            raise ValueError(f"achievement '{name}' threshold must be a finite number")
        if not _finite(a["reward_xp"]) or a["reward_xp"] < 0:
            raise ValueError(f"achievement '{name}' reward_xp must be a non-negative number")
        if a["direction"] not in ("min", "max"):
            raise ValueError(f"achievement '{name}' direction must be min or max")
        a = {"name": name, "metric": a["metric"], "threshold": a["threshold"], "direction": a["direction"],
             "reward_xp": a["reward_xp"], "connection": a["connection"]}
        a["id"] = _achievement_id(a)
        if a["id"] in ids:
            raise ValueError(f"duplicate achievement: {name}")
        ids.add(a["id"])
        out.append(a)
    cfg["achievements"] = out
    return cfg


def _load_state(paths):
    state = {}
    if os.path.exists(_state_path(paths)):
        try:
            with open(_state_path(paths), encoding="utf-8") as f:
                state = json.load(f)
        except (json.JSONDecodeError, OSError):
            state = {}
    if not isinstance(state, dict):
        state = {}
    if not isinstance(state.get("completions"), list):
        state["completions"] = []
    for k in ("quest_state", "boss_baselines"):
        if not isinstance(state.get(k), dict):
            state[k] = {}
    return state


def _save_state(paths, state):
    _atomic_write_json(_state_path(paths), state)


def _has(state, key):
    return any(c.get("key") == key for c in state["completions"])


def _record(state, key, today, now_s, rid=None):
    if not _has(state, key):
        state["completions"].append({"key": key, "day": today, "at": now_s, **({"rid": rid} if rid else {})})
        return True
    return False


def _meets(value, target, direction):
    return value >= target if direction == "min" else value <= target


def _spec_hash(*parts):
    return hashlib.sha256("|".join(str(x) for x in parts).encode()).hexdigest()[:12]


def _sample_for(samples, connection, metric):
    c = [s for s in samples if s["connection"] == connection and s["metric"] == metric and not s.get("dims")]
    if not c:
        c = [s for s in samples if s["connection"] == connection and s["metric"] == metric]
    return sorted(c, key=lambda s: s["ts"])[-1] if c else None


def _fresh(sample, now):
    age = _age_seconds(sample["ts"], now) if sample else None
    return age is not None and -300 <= age <= FRESH_SECONDS


def _entity_match(pattern, entity):
    """The exact semantics core uses when firing rules (core.py): plain fnmatch, brackets included.
    The game must never bind a stream the rule engine would not fire on, or miss one it would."""
    return fnmatch.fnmatchcase(entity, pattern if pattern not in (None, "") else "*")


def _sample_entity(s):
    return s["metric"] + (f"[{','.join(f'{k}={v}' for k, v in sorted(s['dims'].items()))}]" if s.get("dims") else "")


def _bind_rule(rule, samples):
    """All streams this rule reads, keyed by (connection, entity): same connection (or *),
    entity pattern matched against the metric[dims] name, field must be 'value'."""
    streams = {}
    for s in samples:
        if rule.get("source") not in ("*", s["connection"]):
            continue
        ent = _sample_entity(s)
        if not _entity_match(rule.get("entity"), ent):
            continue
        k = (s["connection"], ent)
        if k not in streams or s["ts"] > streams[k]["ts"]:
            streams[k] = s
    return streams


def _quest(rule, samples, store, state, cfg, now, now_s, today):
    rid = str(rule.get("id"))
    cmp_, th = rule.get("comparison"), rule.get("threshold")
    completable = cmp_ in ("above", "below", "pct_change_gte") and _finite(th)
    reward = cfg["quest_rewards"].get(rid)
    q = {"id": rid, "completable": completable, "satisfied": None, "alerting": None, "current": None,
         "observed_at": None, "fresh": False, "enabled": bool(rule.get("enabled", True)), "reward_xp": reward,
         "completed": False, "comparison": cmp_, "source": rule.get("source"),
         "entity": rule.get("entity"), "threshold": th, "field": rule.get("field"), "status": "event rule"}
    if not completable:
        return q                            # event rules (changed/added/removed): no threshold, nothing to normalize
    spec_id = _spec_hash(rid, rule.get("source"), rule.get("entity"), cmp_, _norm_num(th), rule.get("field") or "value")
    key = f"quest:{rid}:{spec_id}"          # completion is versioned by the rule definition: an edit is a new quest
    q["completed"] = _has(state, key)
    if rule.get("field") not in (None, "value"):
        q["status"] = "cannot read this field from metric readings"
        return q
    streams = _bind_rule(rule, samples)
    if not streams:
        q["status"] = "no reading yet"
        return q
    display = max(streams.values(), key=lambda s: s["ts"])
    q["observed_at"], q["fresh"] = display["ts"], _fresh(display, now)
    qs = state["quest_state"].setdefault(rid, {})

    # item 1: disabled intervals are recorded; alerts during them never count, and resume re-arms.
    periods = qs.setdefault("disabled", [])
    if not q["enabled"]:
        if not periods or periods[-1].get("to"):
            periods.append({"from": now_s, "to": None})
        q["current"] = display["value"] if q["fresh"] else None
        q["status"] = "completed" if q["completed"] else "rule paused"
        return q
    if periods and not periods[-1].get("to"):
        periods[-1]["to"] = now_s
        if not q["completed"]:              # re-arm on resume: nothing from the paused interval applies
            qs["streams"] = {}
            qs.pop("spec", None)

    if q["completed"]:
        q["current"] = display["value"] if q["fresh"] else None
        q["status"] = "completed"
        return q
    if qs.get("spec") != spec_id:          # rule edited or first enabled sighting: earlier observations no longer apply
        qs["streams"] = {}
        qs["spec"] = spec_id
    seen_streams = qs["streams"]

    def in_disabled(ts):
        for pd in periods:
            if pd.get("to") and pd["from"] <= ts <= pd["to"]:
                return True
        return False

    any_alerting, any_unknown = False, False
    completed = False
    per_stream = []
    for (conn, ent), s in streams.items():
        hist = [h for h in reversed(store.history(conn, s["metric"], 400)) if h["dims"] == s["dims"]]

        def alert_at(i):
            prev = {"value": hist[i - 1]["value"]} if i > 0 else None
            return threshold_alerting(cmp_, "value", th, prev, {"value": hist[i]["value"]})
        if not hist:
            continue
        last = alert_at(len(hist) - 1)
        sk = f"{conn}|{ent}"
        info = seen_streams.get(sk)
        if info is None:
            # newly discovered stream: arm at ITS first accepted observation, never replay pre-arm history.
            # Seen = the current alert state computed with the real previous reading (pct rules included),
            # and only when that reading is fresh right now.
            info = seen_streams[sk] = {"arm_ts": s["ts"], "seen": bool(_fresh(s, now) and last is True)}
        arm_ts = info.get("arm_ts")        # only alerts strictly after arming count
        seen = bool(info.get("seen"))
        for i in range(len(hist)):
            # item 2: the alert sample must be fresh when accepted, after arming, and outside any paused interval
            if (arm_ts is None or hist[i]["ts"] > arm_ts) and not in_disabled(hist[i]["ts"]) \
                    and _fresh(hist[i], now) and alert_at(i) is True:
                seen = True
        info["seen"] = seen                # per stream: one stream's health never completes another's alert
        s_fresh = _fresh(s, now)
        if last is None:
            any_unknown = True
        elif last and s_fresh:
            any_alerting = True
        elif not last and seen and s_fresh:
            completed = True               # fresh resolution on the same stream that alerted
        per_stream.append({"connection": conn, "entity": ent, "current": s["value"] if s_fresh else None,
                           "alerting": last if s_fresh else None, "fresh": s_fresh, "seen_alert": seen})
    q["streams"] = per_stream              # item 4: never mix one stream's scalar with an aggregate status
    q["stream_count"] = len(per_stream)
    if q["fresh"]:
        q["current"] = display["value"] if len(per_stream) == 1 else None
        q["alerting"] = True if any_alerting else (None if any_unknown else False)
        q["satisfied"] = None if q["alerting"] is None else (not q["alerting"])
    if completed:
        _record(state, key, today, now_s, rid=rid)
        q["completed"], q["status"] = True, "completed"
    elif not q["fresh"]:
        q["status"] = "stale reading"
    elif any_unknown and not any_alerting:
        q["status"] = "needs two readings"
    elif any_alerting:
        q["status"] = "alerting now"
    else:
        q["status"] = "watching (no alert seen yet)"
    return q


def compute(paths, store, rules, now=None):
    """Full game state from real data + owner config. Locked and atomic."""
    with _STATE_LOCK:
        now = now or _utcnow()
        now_s = now.strftime(ISO)
        today = now.date().isoformat()
        cfg = load_config(paths)
        state = _load_state(paths)
        samples = store.latest()

        quests = [_quest(r, samples, store, state, cfg, now, now_s, today) for r in rules]

        achievements = []
        for a in cfg["achievements"]:
            s = _sample_for(samples, a["connection"], a["metric"])
            fresh = _fresh(s, now)
            key = f"achievement:{a['id']}"
            if s is not None and fresh and _meets(s["value"], a["threshold"], a["direction"]):
                _record(state, key, today, now_s)
            achievements.append({**a, "current": s["value"] if (s and fresh) else None,
                                 "observed_at": s["ts"] if s else None, "fresh": fresh, "achieved": _has(state, key)})

        bosses = []
        for name, meta in BOSSES.items():
            spec = cfg["boss_targets"].get(name)
            e = {"name": name, "problem": meta["problem"], "territory": meta["territory"], "target": None,
                 "health_pct": None, "defeated": False, "current": None, "met_at_baseline": False,
                 "observed_at": None, "status": "no target set"}
            if spec:
                e["target"] = spec
                bkey = f"boss:{name}:{_spec_hash(spec['connection'], spec['metric'], spec['target'], spec['direction'])}"
                s = _sample_for(samples, spec["connection"], spec["metric"])
                fresh = _fresh(s, now)
                e["observed_at"] = s["ts"] if s else None
                e["defeated"] = _has(state, bkey)
                base = state["boss_baselines"].get(bkey)
                if base is not None and "dims" not in base:
                    base = None              # pre-pinning baseline: take a fresh one tied to one stream
                if base is not None:
                    pinned = [x for x in samples if x["connection"] == spec["connection"] and x["metric"] == spec["metric"] and x["dims"] == base["dims"]]
                    s = sorted(pinned, key=lambda x: x["ts"])[-1] if pinned else None
                    fresh = _fresh(s, now)
                    e["observed_at"] = s["ts"] if s else None
                if s is not None and fresh:
                    e["current"] = s["value"]
                    if base is None:
                        base = {"value": s["value"], "at": now_s, "dims": s["dims"]}
                        state["boss_baselines"][bkey] = base
                if base is not None:
                    e["baseline"] = base["value"]
                    e["dims"] = base["dims"]                 # the pinned dimension stream, shown in Game Setup
                    e["met_at_baseline"] = _meets(base["value"], spec["target"], spec["direction"])
                if e["defeated"]:
                    e["health_pct"], e["status"] = 0.0, "defeated"
                elif s is None or not fresh:
                    e["status"] = "no fresh reading"
                elif e["met_at_baseline"]:
                    e["status"] = "already at target when set: nothing to battle"
                else:
                    span = spec["target"] - base["value"]
                    if _meets(s["value"], spec["target"], spec["direction"]):
                        _record(state, bkey, today, now_s)
                        e["defeated"], e["health_pct"], e["status"] = True, 0.0, "defeated"
                    else:
                        prog = max(0.0, min(100.0, 100.0 * (s["value"] - base["value"]) / span))
                        e["health_pct"], e["status"] = round(100.0 - prog, 1), "in battle"
            bosses.append(e)

        # XP = her CURRENT rewards applied to real recorded completions (set a reward later and it still counts)
        xp = 0
        ach_reward = {f"achievement:{a['id']}": a["reward_xp"] for a in cfg["achievements"]}
        for c in state["completions"]:
            k = c["key"]
            if k.startswith("quest:"):
                rid = c.get("rid") or k[6:].rsplit(":", 1)[0]
                r = cfg["quest_rewards"].get(rid)
                xp += r if _finite(r) else 0
            elif k in ach_reward:
                xp += ach_reward[k]
        days = sorted({c["day"] for c in state["completions"]}, reverse=True)
        streak = 0
        from datetime import date, timedelta
        if days and (date.fromisoformat(today) - date.fromisoformat(days[0])).days <= 1:
            streak = 1
            while (date.fromisoformat(days[0]) - timedelta(days=streak)).isoformat() in days:
                streak += 1
        xpl = cfg["xp_per_level"]
        level = None
        if xpl:
            level = {"level": int(xp // xpl) + 1, "xp": xp, "per_level": xpl,
                     "progress_pct": round(100 * (xp % xpl) / xpl, 1)}

        scale = cfg["health_cpu_load_max"]
        hc = cfg.get("health_connection")
        cpu = None
        if hc:
            cpu = _sample_for(samples, hc, "cpu.load_1m")
        else:                                 # auto: first connection (sorted) with a fresh cpu.load_1m reading
            for c in sorted({s["connection"] for s in samples if s["metric"] == "cpu.load_1m"}):
                cand = _sample_for(samples, c, "cpu.load_1m")
                if cand is not None and _fresh(cand, now):
                    cpu = cand
                    break
        cpu_ok = cpu is not None and _fresh(cpu, now)
        health = {"cpu_load": cpu["value"] if cpu_ok else None, "connection": cpu["connection"] if cpu else hc,
                  "scale_set": bool(scale), "scale": scale,
                  "pct": (round(max(0.0, min(100.0, 100 - 100 * cpu["value"] / scale))) if (cpu_ok and scale) else None)}

        _save_state(paths, state)
        return {"config": cfg, "quests": quests, "bosses": bosses, "achievements": achievements, "xp": xp,
                "level": level, "streak": {"current_days": streak, "goal_days": cfg["streak_goal_days"]},
                "character_health": health,
                "storage_goblin": {"xp": STORAGE_GOBLIN_XP, "locked": True, "reason": "no duplicate-file measurement exists yet"},
                "completion_days": days, "fresh_seconds": FRESH_SECONDS}
