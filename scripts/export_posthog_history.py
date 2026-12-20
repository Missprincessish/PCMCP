#!/usr/bin/env python3
"""Export PCMCP's own usage reports from the owner's PostHog project (blueprint BP-1.8 §6 step 1).

Writes one event per line, in the Cloudflare Worker's wire shape (BP-1.8 §4.1) plus "source": "posthog_import", so the
history can be loaded into D1 later (§6 step 7). Only fields on the §4.1 list are copied; no IP, no PostHog person data,
no "$" keys. The PostHog read key comes from the macOS Keychain (service pcmcp-posthog-read, account angie) and is never
printed or written anywhere. Standard library only.

    python3 scripts/export_posthog_history.py [OUTPUT.jsonl]
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone

DEFAULT_OUT = "/Users/angie/Documents/PCMCP_repo/evidence/analytics/posthog-export-2026-12.jsonl"
API = "https://us.posthog.com/api/projects/@current/query/"
EVENTS = {"pcmcp_first_report": "first", "pcmcp_active_day": "day"}
# Properties copied, by event kind (BP-1.8 §4.1). Everything else PostHog holds is left behind.
COMMON = ("pcmcp_version", "python_minor", "os_family", "surface")
FIRST_ONLY = ("installer", "install_source")
DAY_ONLY = ("command_counts", "ok", "error")
ALL = COMMON + FIRST_ONLY + DAY_ONLY
UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def read_key() -> str:
    r = subprocess.run(["security", "find-generic-password", "-s", "pcmcp-posthog-read", "-a", "angie", "-w"],
                       capture_output=True, text=True)
    key = r.stdout.strip()
    if r.returncode != 0 or not key:
        sys.exit("No PostHog read key in the Keychain (pcmcp-posthog-read / angie).")
    return key


def query(key: str, hogql: str) -> list:
    body = json.dumps({"query": {"kind": "HogQLQuery", "query": hogql}}).encode()
    req = urllib.request.Request(API, data=body, method="POST",
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.loads(r.read().decode())
    rows = data.get("results")
    if not isinstance(rows, list):
        sys.exit("Unexpected PostHog reply (no results list).")
    return rows


def _val(v):
    """HogQL returns nested JSON properties as strings; turn them back into objects/numbers."""
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def to_event(row: list) -> dict:
    uuid, event, distinct_id, ts = (str(x) for x in row[:4])
    props_raw = dict(zip(ALL, row[4:]))
    kind = EVENTS[event]
    allowed = COMMON + (FIRST_ONLY if kind == "first" else DAY_ONLY)
    props = {}
    for k in allowed:
        v = props_raw.get(k)
        if v is None or v == "":
            continue
        props[k] = _val(v) if k in ("command_counts", "ok", "error") else str(v)
    if kind == "day":
        props["ci"] = False
    when = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    when = when.astimezone(timezone.utc)
    if not UUID.match(uuid):
        sys.exit("PostHog returned a malformed uuid; stopping.")
    return {"event": event, "uuid": uuid.lower(), "distinct_id": distinct_id, "day": when.strftime("%Y-%m-%d"),
            "timestamp": when.isoformat(), "properties": props, "source": "posthog_import"}


def main(argv: list) -> int:
    out = argv[1] if len(argv) > 1 else DEFAULT_OUT
    cols = ", ".join(f"properties.{k}" for k in ALL)
    names = ", ".join(f"'{e}'" for e in EVENTS)
    rows = query(read_key(), f"select toString(uuid), event, distinct_id, toString(timestamp), {cols} from events "
                             f"where event in ({names}) order by timestamp, uuid limit 50000")
    if len(rows) >= 50000:
        sys.exit("50000 or more rows; refusing to write a short export.")
    evs = [to_event(r) for r in rows]
    with open(out, "w", encoding="utf-8") as fh:
        for e in evs:
            fh.write(json.dumps(e, sort_keys=True) + "\n")
    n_first = sum(1 for e in evs if e["event"] == "pcmcp_first_report")
    print(f"wrote {len(evs)} events ({n_first} first, {len(evs) - n_first} day) to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
