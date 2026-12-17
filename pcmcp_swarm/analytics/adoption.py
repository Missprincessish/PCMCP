"""PCMCP adoption report: reads what the shared engine already stored for PyPI and GitHub connections.

No new collector and no network call: it only summarises stored samples. Rules kept from the spec:
- The headline PyPI count INCLUDES mirrors. The without-mirrors count is shown beside it, never instead of it.
- Downloads, clones and page views are different things and are never added together.
- GitHub clones/views are not downloads or installs, and they only exist if the owner stored a token.
- Totals say how many days they cover. pypistats keeps about 180 days, so a total is "since we started storing",
  not "all time", unless the owner says otherwise.
- Usage reporting is separate and not part of this report. Nothing here is a count of users or installations.
"""
from __future__ import annotations

import datetime as _dt

from ..util import now_iso


def _days(rows):
    by = {}
    for r in rows:
        d = r["dims"].get("day")
        if d:
            by[d] = r["value"]
    return by


def _window(by, n, today):
    cut = (today - _dt.timedelta(days=n)).isoformat()
    vals = [v for d, v in by.items() if d > cut]
    return int(sum(vals)), len(vals)


def build(engine, today=None) -> dict:
    today = today or _dt.datetime.utcnow().date()
    out = {"schema": "pcmcp.adoption_report", "schema_version": 1, "generated_at": now_iso(),
           "pypi": [], "github": [], "notes": []}
    for c in engine.list():
        cid = c["id"]
        if c["type"] == "pypi":
            sel = {}
            for key, m in (("with_mirrors", "pypi.downloads_daily_with_mirrors"), ("without_mirrors", "pypi.downloads_daily_without_mirrors")):
                rows = engine.store.history(cid, m, 100000)
                by = _days(rows)
                if not by:
                    continue
                t7, n7 = _window(by, 7, today); t30, n30 = _window(by, 30, today)
                sel[key] = {"stored_total": int(sum(by.values())), "days_stored": len(by), "first_day": min(by), "last_day": max(by),
                            "last_7_days": t7, "days_in_last_7": n7, "last_30_days": t30, "days_in_last_30": n30,
                            "latest_day_value": int(by[max(by)])}
            if sel:
                out["pypi"].append({"connection": cid, "package": c["params"].get("package"), "headline": "with_mirrors",
                                    "series": sel, "last_status": c["last_status"], "last_collected": c["last_collected"]})
        elif c["type"] == "github":
            latest = {r["metric"]: r for r in engine.store.latest(cid)}
            g = {"connection": cid, "repo": c["params"].get("repo"), "last_status": c["last_status"], "last_collected": c["last_collected"],
                 "public": {}, "traffic_not_downloads": {}}
            for k in ("stars", "forks", "open_issues", "watchers", "releases"):
                r = latest.get("github." + k)
                if r:
                    g["public"][k] = {"value": int(r["value"]), "observed": r["ts"]}
            for k in ("clones", "views"):
                by = _days(engine.store.history(cid, f"github.traffic_{k}_daily", 100000))
                if by:
                    t14, n = _window(by, 14, today)
                    g["traffic_not_downloads"][k] = {"last_14_days": t14, "days": n}
            if g["public"] or g["traffic_not_downloads"]:
                out["github"].append(g)
    if not out["pypi"] and not out["github"]:
        out["notes"].append("Nothing stored yet. Add and collect a PyPI and a GitHub connection first (see ANALYTICS.md).")
    out["notes"] += [
        "PyPI headline = downloads WITH mirrors. Downloads are download events, not unique users or installations.",
        "GitHub clones and views are not downloads. GitHub does not report source-archive downloads. Clones need your own token.",
        "Totals cover only the days stored here (pypistats keeps about 180 days), not necessarily all time.",
        "Local analytics stay on disk and are not sent by this report; release builds send daily PostHog usage reports by default unless disabled (`pcmcp analytics reporting status`, `pcmcp analytics reporting off`, or DO_NOT_TRACK=1)."]
    return out


def render(rep) -> str:
    L = []
    for p in rep["pypi"]:
        L.append(f"PyPI {p['package']}  (connection {p['connection']}, last status {p['last_status'] or 'never collected'})")
        for key, label in (("with_mirrors", "headline, with mirrors"), ("without_mirrors", "without mirrors")):
            s = p["series"].get(key)
            if s:
                L.append(f"  {label:<24}{s['stored_total']:>10,} stored over {s['days_stored']} days ({s['first_day']} to {s['last_day']}); "
                         f"last 7d {s['last_7_days']:,} ({s['days_in_last_7']} days of data); last 30d {s['last_30_days']:,} ({s['days_in_last_30']} days)")
    for g in rep["github"]:
        L.append(f"GitHub {g['repo']}  (connection {g['connection']}, last status {g['last_status'] or 'never collected'})")
        L.append("  " + (", ".join(f"{k} {v['value']:,}" for k, v in g["public"].items()) or "no public stats stored"))
        for k, v in g["traffic_not_downloads"].items():
            L.append(f"  {k} last 14d {v['last_14_days']:,} over {v['days']} days (NOT downloads)")
    return "\n".join(L + [""] + ["- " + n for n in rep["notes"]])
