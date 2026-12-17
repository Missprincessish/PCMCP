"""Local SQLite store for samples (standard library only). Lives under <data_dir>/analytics/."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from ..util import now_iso, parse_iso
import datetime as _dt

DEFAULT_RETENTION_DAYS = 90


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.path), timeout=30.0)
        self.db.execute("PRAGMA busy_timeout=30000")
        self.db.execute("PRAGMA synchronous=NORMAL")
        mode = self.db.execute("PRAGMA journal_mode").fetchone()
        if not mode or str(mode[0]).lower() != "wal":
            self.db.execute("PRAGMA journal_mode=WAL")
        has_table = self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='samples'"
        ).fetchone()
        has_index = self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name='ix_cm'"
        ).fetchone()
        if not has_table or not has_index:
            self.db.execute("""CREATE TABLE IF NOT EXISTS samples(
                id INTEGER PRIMARY KEY, connection TEXT NOT NULL, source TEXT NOT NULL, metric TEXT NOT NULL,
                value REAL NOT NULL, unit TEXT, kind TEXT, ts TEXT NOT NULL, dims TEXT)""")
            self.db.execute("CREATE INDEX IF NOT EXISTS ix_cm ON samples(connection, metric, ts)")
            self.db.commit()

    def close(self):
        self.db.close()

    def add(self, samples) -> int:
        for s in samples:   # day-keyed rows (daily stats) replace the earlier copy of the same day
            if "day" in s["dims"]:
                self.db.execute("DELETE FROM samples WHERE connection=? AND metric=? AND dims=?",
                                (s["connection"], s["metric"], json.dumps(s["dims"], sort_keys=True)))
        rows = [(s["connection"], s["source"], s["metric"], float(s["value"]), s["unit"], s["kind"], s["ts"],
                 json.dumps(s["dims"], sort_keys=True)) for s in samples]
        self.db.executemany("INSERT INTO samples(connection,source,metric,value,unit,kind,ts,dims) VALUES(?,?,?,?,?,?,?,?)", rows)
        self.db.commit()
        return len(rows)

    def _row(self, r):
        return {"connection": r[0], "source": r[1], "metric": r[2], "value": r[3], "unit": r[4], "kind": r[5],
                "ts": r[6], "dims": json.loads(r[7] or "{}")}

    def latest(self, connection=None) -> list:
        q = ("SELECT connection,source,metric,value,unit,kind,ts,dims FROM samples s WHERE id=("
             "SELECT id FROM samples WHERE connection=s.connection AND metric=s.metric AND dims=s.dims "
             "ORDER BY ts DESC, id DESC LIMIT 1)")
        args = []
        if connection:
            q += " AND connection=?"
            args.append(connection)
        return [self._row(r) for r in self.db.execute(q + " ORDER BY connection, metric", args)]

    def history(self, connection, metric, limit=100) -> list:
        cur = self.db.execute("SELECT connection,source,metric,value,unit,kind,ts,dims FROM samples "
                              "WHERE connection=? AND metric=? ORDER BY ts DESC, id DESC LIMIT ?", (connection, metric, limit))
        return [self._row(r) for r in cur]

    def day_series(self, connection, metric) -> list:
        """[(day, value)] oldest first, one row per UTC day (day-keyed rows replace earlier copies, so no double counting)."""
        cur = self.db.execute("SELECT dims,value FROM samples WHERE connection=? AND metric=?", (connection, metric))
        d = {}
        for dims, v in cur:
            day = (json.loads(dims or "{}")).get("day")
            if day:
                d[day] = v
        return sorted(d.items())

    def count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM samples").fetchone()[0]

    def delete_connection(self, connection) -> int:
        n = self.db.execute("DELETE FROM samples WHERE connection=?", (connection,)).rowcount
        self.db.commit()
        return n

    def prune(self, days=DEFAULT_RETENTION_DAYS) -> int:
        cutoff = (parse_iso(now_iso()) - _dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        # Adoption history is the point of keeping a local copy (pypistats forgets after about 180 days), so these
        # daily aggregate counts are exempt from pruning. They hold no personal data and no file information.
        n = self.db.execute("DELETE FROM samples WHERE ts<? AND metric NOT LIKE 'pypi.downloads_%' AND metric NOT LIKE 'posthog.%' "
                            "AND metric NOT IN ('github.release_asset_downloads')", (cutoff,)).rowcount
        self.db.commit()
        return n
