"""The ONE shared state engine.   Connect -> Observe -> Normalize -> Compare -> Record -> Analyze -> Report/Alert

Every connector (a folder watcher, PyPI, GitHub, an MCP server...) is only an edge that returns Observations.
This file is the only place that compares, records, applies rules and writes receipts, so a file event and a
numeric counter go through exactly the same code.

Vocabulary (from the owner's spec, 2026-11-28):
  Source   a connection (authorized device, folder, account, service or tool)
  Entity   one monitored object inside a source (a file, a metric on a day, a video...)
  State    the selected fields of an entity at an observation time, plus freshness
  Change   previous and current values with a deterministic event id and provenance
  Rule     scope + comparison + threshold, destination = receipt. Read-only: no action is ever executed here.
  Receipt  what was observed, what changed, what a rule decided, result, errors. Append-only, secrets redacted.
Missing, stale, inaccessible and deleted are different things: an inaccessible source NEVER produces a deletion.
"""
from __future__ import annotations

import fnmatch
import json
import sqlite3

from ..util import append_jsonl, append_jsonl_batch, canonical_json, now_iso, sha256_bytes

COMPARISONS = ("changed", "added", "removed", "above", "below", "pct_change_gte")
_EVENT_ID_CHUNK_SIZE = 500


def threshold_alerting(comparison, field, threshold, prev_fields, cur_fields):
    """The one numeric comparison, shared by rule firing and the SideQuest game layer.
    State semantics: is the condition true OF THESE READINGS (rule firing adds its own crossing check).
    Returns True/False, or None when it cannot be evaluated (missing/non-numeric current value,
    or pct_change_gte without a usable previous reading - a percent change is only real against a prior reading)."""
    cv = (cur_fields or {}).get(field)
    if not isinstance(cv, (int, float)) or isinstance(cv, bool):
        return None
    if comparison == "above":
        return cv > threshold
    if comparison == "below":
        return cv < threshold
    if comparison == "pct_change_gte":
        pv = (prev_fields or {}).get(field)
        if not isinstance(pv, (int, float)) or isinstance(pv, bool) or pv == 0:
            return None
        return abs(cv - pv) / abs(pv) * 100 >= threshold
    return None


def observation(entity: str, fields: dict, observed_at: str | None = None, entity_type: str = "entity") -> dict:
    """Normalized form every adapter produces. fields: flat {name: str|int|float|bool}."""
    clean = {}
    for k, v in fields.items():
        if isinstance(v, (str, int, float, bool)) or v is None:
            clean[str(k)[:60]] = v
        else:
            raise ValueError(f"field {k!r}: only flat str/number/bool values are allowed")
    return {"entity": str(entity)[:400], "type": entity_type, "fields": clean, "observed_at": observed_at or now_iso()}


class Core:
    def __init__(self, store, receipts_path, redact=()):
        self.db: sqlite3.Connection = store.db
        self.receipts_path = receipts_path
        self.redact = [r for r in redact if r]
        existing = {
            r[0] for r in self.db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('states','changes','rules','source_status')"
            )
        }
        if len(existing) < 4:
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS states(source TEXT, entity TEXT, type TEXT, fields TEXT, observed_at TEXT,
                last_seen TEXT, status TEXT, PRIMARY KEY(source, entity));
            CREATE TABLE IF NOT EXISTS changes(event_id TEXT PRIMARY KEY, source TEXT, entity TEXT, ctype TEXT,
                prev TEXT, cur TEXT, observed_at TEXT, recorded_at TEXT, provenance TEXT);
            CREATE TABLE IF NOT EXISTS rules(id TEXT PRIMARY KEY, spec TEXT);
            CREATE TABLE IF NOT EXISTS source_status(source TEXT PRIMARY KEY, status TEXT, last_ok TEXT, last_error TEXT, checked_at TEXT);
            """)
            self.db.commit()

    # -- receipts -----------------------------------------------------------
    def _format_receipt(self, kind, source, **kw) -> tuple[dict, dict]:
        r = {"schema": "pcmcp.receipt", "schema_version": 1, "kind": kind, "source": source, "at": now_iso(), **kw}
        text = json.dumps(r, sort_keys=True)
        for s in self.redact:
            if s:
                text = text.replace(s, "***")
        return r, json.loads(text)

    def receipt(self, kind, source, **kw):
        r, redacted = self._format_receipt(kind, source, **kw)
        append_jsonl(self.receipts_path, redacted)
        return r

    # -- rules --------------------------------------------------------------
    def add_rule(self, spec: dict) -> dict:
        for k in ("id", "source", "comparison"):
            if not spec.get(k):
                raise ValueError(f"rule needs {k}")
        if spec["comparison"] not in COMPARISONS:
            raise ValueError(f"comparison must be one of {COMPARISONS}")
        if spec["comparison"] in ("above", "below", "pct_change_gte") and (not spec.get("field") or (isinstance(spec.get("threshold"), bool) or not isinstance(spec.get("threshold"), (int, float)))):
            raise ValueError("above/below/pct_change_gte need a field and a numeric threshold")
        if spec.get("action") not in (None, "none"):
            raise ValueError("rules cannot run actions here: write/sync actions need separate explicit authorization (not built)")
        spec = {"entity": "*", "field": None, "threshold": None, "action": "none", "destination": "receipt", "enabled": True, **spec}
        self.db.execute("INSERT OR REPLACE INTO rules(id, spec) VALUES(?,?)", (spec["id"], json.dumps(spec, sort_keys=True)))
        self.db.commit()
        return spec

    def rules(self) -> list:
        return [json.loads(r[0]) for r in self.db.execute("SELECT spec FROM rules ORDER BY id")]

    def remove_rule(self, rid) -> bool:
        n = self.db.execute("DELETE FROM rules WHERE id=?", (rid,)).rowcount
        self.db.commit()
        return bool(n)

    def _fires(self, rule, ch, cur_fields, prev_fields):
        c, f, t = rule["comparison"], rule.get("field"), rule.get("threshold")
        if c in ("changed", "added", "removed"):
            if ch["ctype"] != c:
                return None
            if f and c == "changed" and (prev_fields or {}).get(f) == (cur_fields or {}).get(f):
                return None
            return f"{c}"
        cv = (cur_fields or {}).get(f)
        if not isinstance(cv, (int, float)) or isinstance(cv, bool):
            return None
        now = threshold_alerting(c, f, t, prev_fields, cur_fields)
        before = threshold_alerting(c, f, t, None, prev_fields)
        if not now or before:
            return None                                   # rules fire on the crossing, not on a continuing state
        if c == "above":
            return f"{f} {cv} above {t}"
        if c == "below":
            return f"{f} {cv} below {t}"
        pv = (prev_fields or {}).get(f)
        pct = abs(cv - pv) / abs(pv) * 100
        return f"{f} moved {pct:.1f}% ({pv} to {cv})"

    # -- the one comparison path -------------------------------------------
    def ingest(self, source: str, observations: list, complete: bool = False) -> dict:
        """Record one successful look at `source`. complete=True means the list is the whole source
        (a folder listing): only then may an absent entity be recorded as removed."""
        stats = {"observed": len(observations), "added": 0, "changed": 0, "removed": 0, "unchanged": 0, "stale_ignored": 0, "alerts": 0}
        seen = set()
        rules = [r for r in self.rules() if r["enabled"] and r["source"] in (source, "*")]
        existing = {
            row[0]: (json.loads(row[1]), row[2], row[3])
            for row in self.db.execute("SELECT entity, fields, observed_at, status FROM states WHERE source=?", (source,))
        }
        state_upserts: dict[str, tuple] = {}
        state_deletes: list[tuple] = []
        pending: list[tuple] = []

        for o in observations:
            ent = o["entity"]
            seen.add(ent)
            row = existing.get(ent)
            prev = row[0] if row else None
            if row and row[1] and o["observed_at"] < row[1]:
                stats["stale_ignored"] += 1                      # out-of-order: never overwrite newer state
                pending.append(("stale_ignored", {"entity": ent, "observed_at": o["observed_at"], "newer_than": row[1]}))
                continue
            if row is None or row[2] == "deleted":
                ctype = "added"
            elif prev != o["fields"]:
                ctype = "changed"
            else:
                ctype = None
            existing[ent] = (o["fields"], o["observed_at"], "present")
            if ctype is None:
                stats["unchanged"] += 1
                continue
            state_upserts[ent] = (source, ent, o["type"], json.dumps(o["fields"], sort_keys=True), o["observed_at"], now_iso(), "present")
            stats[ctype] += 1
            pending.append(("change", (ent, ctype, None if ctype == "added" else prev, o["fields"], o["observed_at"])))

        if complete:
            for ent, (prev, prev_obs, status) in list(existing.items()):
                if status != "present" or ent in seen:
                    continue
                ts = now_iso()
                existing[ent] = (prev, prev_obs, "deleted")
                state_deletes.append((ts, source, ent))
                stats["removed"] += 1
                pending.append(("change", (ent, "removed", prev, None, ts)))

        change_rows, receipts = self._prepare_changes(source, pending, rules, stats)
        if state_upserts:
            self.db.executemany("INSERT OR REPLACE INTO states VALUES(?,?,?,?,?,?,?)", list(state_upserts.values()))
        if state_deletes:
            self.db.executemany("UPDATE states SET status='deleted', last_seen=? WHERE source=? AND entity=?", state_deletes)
        if change_rows:
            self.db.executemany("INSERT INTO changes VALUES(?,?,?,?,?,?,?,?,?)", change_rows)
        now = now_iso()
        self.db.execute("INSERT OR REPLACE INTO source_status VALUES(?,?,?,?,?)", (source, "ok", now, None, now))
        self.db.commit()
        _, obs_receipt = self._format_receipt("observed", source, **stats)
        receipts.append(obs_receipt)
        append_jsonl_batch(self.receipts_path, receipts)
        return stats

    def source_failed(self, source: str, error: str):
        """Inaccessible is its own state. Entities keep their last known values and are NOT marked deleted."""
        prev = self.db.execute("SELECT last_ok FROM source_status WHERE source=?", (source,)).fetchone()
        self.db.execute("INSERT OR REPLACE INTO source_status VALUES(?,?,?,?,?)", (source, "inaccessible", prev[0] if prev else None, error[:200], now_iso()))
        self.db.commit()
        self.receipt("source_inaccessible", source, error=error[:200], note="no entities were marked deleted")

    def _prepare_changes(self, source, pending, rules, stats) -> tuple[list[tuple], list[dict]]:
        candidates = []
        for kind, payload in pending:
            if kind == "change":
                ent, ctype, prev, cur, observed_at = payload
                eid = sha256_bytes(canonical_json([source, ent, ctype, prev, cur, observed_at]))
                candidates.append((eid, ent, ctype, prev, cur, observed_at))

        existing_eids = set()
        if candidates:
            unique_eids = list(dict.fromkeys(c[0] for c in candidates))
            for i in range(0, len(unique_eids), _EVENT_ID_CHUNK_SIZE):
                chunk = unique_eids[i:i + _EVENT_ID_CHUNK_SIZE]
                placeholders = ",".join("?" * len(chunk))
                existing_eids.update(
                    r[0] for r in self.db.execute(
                        f"SELECT event_id FROM changes WHERE event_id IN ({placeholders})",
                        chunk,
                    )
                )

        change_rows = []
        receipts = []
        seen_eids = set()
        cand_idx = 0
        for kind, payload in pending:
            if kind == "stale_ignored":
                _, redacted = self._format_receipt("stale_ignored", source, **payload)
                receipts.append(redacted)
                continue
            eid, ent, ctype, prev, cur, observed_at = candidates[cand_idx]
            cand_idx += 1
            if eid in existing_eids or eid in seen_eids:
                continue                                        # same event replayed: recorded once
            seen_eids.add(eid)
            change_rows.append((eid, source, ent, ctype, json.dumps(prev, sort_keys=True), json.dumps(cur, sort_keys=True), observed_at, now_iso(), "pcmcp.core"))
            ch = {"event_id": eid, "ctype": ctype}
            _, redacted = self._format_receipt("change", source, entity=ent, change=ctype, previous=prev, current=cur, event_id=eid, observed_at=observed_at)
            receipts.append(redacted)
            for r in rules:
                if not fnmatch.fnmatchcase(ent, r["entity"]):
                    continue
                why = self._fires(r, ch, cur, prev)
                if why:
                    stats["alerts"] += 1
                    _, alert_redacted = self._format_receipt("alert", source, rule=r["id"], entity=ent, reason=why, event_id=eid, action="none", result="recorded")
                    receipts.append(alert_redacted)
        return change_rows, receipts

    def _change(self, source, entity, ctype, prev, cur, observed_at, rules, stats):
        change_rows, receipts = self._prepare_changes(source, [("change", (entity, ctype, prev, cur, observed_at))], rules, stats)
        if change_rows:
            self.db.executemany("INSERT INTO changes VALUES(?,?,?,?,?,?,?,?,?)", change_rows)
            append_jsonl_batch(self.receipts_path, receipts)

    # -- reading ------------------------------------------------------------
    def changes(self, source=None, limit=50) -> list:
        q, a = "SELECT event_id,source,entity,ctype,prev,cur,observed_at FROM changes", []
        if source:
            q += " WHERE source=?"; a.append(source)
        rows = self.db.execute(q + " ORDER BY recorded_at DESC, rowid DESC LIMIT ?", (*a, limit)).fetchall()
        return [{"event_id": r[0], "source": r[1], "entity": r[2], "type": r[3], "previous": json.loads(r[4]), "current": json.loads(r[5]), "observed_at": r[6]} for r in rows]

    def source_status_all(self) -> list:
        return [{"source": r[0], "status": r[1], "last_ok": r[2], "last_error": r[3], "checked_at": r[4]}
                for r in self.db.execute("SELECT * FROM source_status ORDER BY source")]

    def states(self, source) -> list:
        return [{"entity": r[0], "fields": json.loads(r[1]), "observed_at": r[2], "status": r[3]}
                for r in self.db.execute("SELECT entity, fields, observed_at, status FROM states WHERE source=? ORDER BY entity", (source,))]
