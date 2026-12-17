"""GitHub repository stats for a repo the owner picks.

Public (no token): stars, forks, open issues, watchers  -> GET /repos/{owner}/{repo}
With the owner's own token (needs push access to the repo): traffic clones/views, last 14 days
  -> GET /repos/{owner}/{repo}/traffic/clones and /traffic/views
GitHub keeps traffic for 14 days only, so collecting on a schedule is what keeps history.
Clones and views are NOT downloads; they include bots, CI and mirrors. Source-archive downloads are not reported by GitHub.
"""
from __future__ import annotations

import re

from . import Connector, ConnectorError, make_sample, register
from ._http import get_json

MAX_RELEASE_PAGES = 20   # 2000 releases; if the count is not finished within this many pages it is refused, not truncated
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


@register
class GitHub(Connector):
    type_id = "github"
    title = "GitHub repository stats"
    auth = "token"
    default_host = "api.github.com"          # token optional: public stats need none, traffic needs the owner's token

    def metrics(self, conn):
        c = [("github.stars", "stars"), ("github.forks", "forks"), ("github.open_issues", "issues"),
             ("github.watchers", "watchers"), ("github.releases", "releases"),
             ("github.release_asset_downloads", "downloads")]
        out = [{"name": n, "unit": u, "kind": "gauge", "description": f"Repository {u} (public)"} for n, u in c]
        for n, d in (("github.traffic_clones_daily", "Git clones per day (needs your token with push access)"),
                     ("github.traffic_clones_unique_daily", "Unique cloners per day (needs your token)"),
                     ("github.traffic_views_daily", "Page views per day (needs your token)"),
                     ("github.traffic_views_unique_daily", "Unique visitors per day (needs your token)")):
            out.append({"name": n, "unit": "count", "kind": "gauge", "description": d, "requires_secret": True})
        return out

    def validate(self, params):
        if not _REPO.match(params.get("repo", "")):
            raise ConnectorError("params.repo must look like owner/name")

    def collect(self, conn, selected, ctx):
        base = conn["params"].get("api_base", "https://api.github.com").rstrip("/")
        repo, cid, want = conn["params"]["repo"], conn["id"], set(selected)
        hdr = {"X-GitHub-Api-Version": "2022-11-28"}
        if ctx.get("secret"):
            hdr["Authorization"] = "Bearer " + ctx["secret"]
        out = []
        if want & {"github.stars", "github.forks", "github.open_issues", "github.watchers"}:
            d = get_json(f"{base}/repos/{repo}", hdr)
            m = {"github.stars": "stargazers_count", "github.forks": "forks_count",
                 "github.open_issues": "open_issues_count", "github.watchers": "subscribers_count"}
            for name, key in m.items():
                if name in want and isinstance(d.get(key), int):
                    out.append(make_sample(cid, "github", name, d[key], name.split(".")[1], "gauge", {"repo": repo}))
        if "github.releases" in want or "github.release_asset_downloads" in want:
            # page through our own URLs (never a Link header from the response, so the host cannot change)
            pub, full, dl = 0, True, 0
            for page in range(1, MAX_RELEASE_PAGES + 1):
                rel = get_json(f"{base}/repos/{repo}/releases?per_page=100&page={page}", hdr, expect=list)
                if not isinstance(rel, list):
                    raise ConnectorError("unexpected releases response from GitHub")
                pub += sum(1 for r in rel if isinstance(r, dict) and not r.get("draft"))
                dl += sum(a.get("download_count", 0) for r in rel if isinstance(r, dict) and not r.get("draft")
                          for a in (r.get("assets") if isinstance(r.get("assets"), list) else [])
                          if isinstance(a, dict) and isinstance(a.get("download_count"), int))
                if len(rel) < 100:
                    full = False
                    break
            if full:   # never store a count that is silently short
                ctx.setdefault("warnings", []).append(f"could not finish counting {repo} releases within {MAX_RELEASE_PAGES} pages ({MAX_RELEASE_PAGES * 100} releases); release count not stored")
            else:
                if "github.releases" in want:
                    out.append(make_sample(cid, "github", "github.releases", pub, "releases", "gauge", {"repo": repo}))
                if "github.release_asset_downloads" in want:     # uploaded release files only; source archives and PyPI are not included
                    out.append(make_sample(cid, "github", "github.release_asset_downloads", dl, "downloads", "gauge", {"repo": repo}))
        for kind, rows_key in (("clones", "clones"), ("views", "views")):
            names = {f"github.traffic_{kind}_daily": "count", f"github.traffic_{kind}_unique_daily": "uniques"}
            if not (want & set(names)):
                continue
            if not ctx.get("secret"):
                # one metric that needs a token must not abort the public ones: skip it and say so
                ctx.setdefault("warnings", []).append(f"{kind} traffic needs a token with push access to {repo}")
                continue
            d = get_json(f"{base}/repos/{repo}/traffic/{kind}", hdr)
            rows = d.get(rows_key, [])
            if not isinstance(rows, list):
                raise ConnectorError(f"unexpected GitHub traffic {kind} response: {rows_key!r} is not a list")
            for row in rows:
                if not isinstance(row, dict):
                    raise ConnectorError(f"unexpected GitHub traffic {kind} row: expected dict, got {type(row).__name__}")
                ts = row.get("timestamp")
                if not isinstance(ts, str) or len(ts) < 10:
                    raise ConnectorError(f"unexpected GitHub traffic {kind} row: invalid timestamp")
                for name, field in names.items():
                    if name in want:
                        if field not in row:
                            raise ConnectorError(f"unexpected GitHub traffic {kind} row: missing {field!r}")
                        out.append(make_sample(cid, "github", name, row[field], "count", "gauge",
                                               {"repo": repo, "day": ts[:10]},
                                               ts=ts.replace("Z", ".000000Z") if "." not in ts else ts))
        return out
