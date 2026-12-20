"""BP-1.8 §6 step 7: turn the PostHog history export (one §4.1-shaped event per line, made by
scripts/export_posthog_history.py) into SQL for D1. Every row is INSERT ... ON CONFLICT(uuid) DO NOTHING with
source 'posthog_import', so running the file again adds nothing. There is no HTTP import route on purpose.

Usage:  python3 scripts/import_history.py <export.jsonl> <out.sql>
        npx wrangler d1 execute pcmcp-analytics --remote --file <out.sql>
The SQL holds install IDs, so write it outside the public repo (it is not committed).
"""
import json
import re
import sys
from datetime import datetime

KIND = {"pcmcp_first_report": "first", "pcmcp_active_day": "day"}
OS = {"Darwin", "Linux", "Windows"}
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def q(v):
    if v is None:
        return "NULL"
    if isinstance(v, int):
        return str(v)
    return "'" + str(v).replace("'", "''") + "'"


def row(ev: dict) -> str:
    p = ev["properties"]
    uuid = ev["uuid"].lower()
    if not UUID.match(uuid) or not DAY.match(ev["day"]) or ev["event"] not in KIND:
        raise ValueError(f"bad line {uuid!r}")
    kind = KIND[ev["event"]]
    counts = "{}"
    if kind == "day":
        cmds = {k: int(v) for k, v in (p.get("command_counts") or {}).items()}
        counts = json.dumps({"commands": cmds, "tools": {}, "errors": {}}, separators=(",", ":"))
    received = int(datetime.fromisoformat(ev["timestamp"]).timestamp())
    vals = [uuid, kind, ev["distinct_id"], ev["day"], p.get("pcmcp_version", ""), p.get("python_minor"),
            p.get("os_family") if p.get("os_family") in OS else "other", p.get("surface"), p.get("installer"),
            p.get("install_source"), 1 if p.get("ci") is True else 0, int(p.get("ok", 0)), int(p.get("error", 0)),
            counts, "posthog_import", received]
    return ("INSERT INTO events (uuid, kind, install_id, day, version, python, os, surface, installer, install_source, ci, ok, err, "
            "counts_json, source, received_at) VALUES (" + ", ".join(q(v) for v in vals) + ") ON CONFLICT(uuid) DO NOTHING;")


def main(src: str, out: str) -> int:
    lines = [json.loads(l) for l in open(src, encoding="utf-8") if l.strip()]
    sql = [row(ev) for ev in lines]
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(sql) + "\n")
    print(f"{len(sql)} rows written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))
