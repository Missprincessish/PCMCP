"""Connections: add, choose metrics, collect, query. Connection settings live in <data_dir>/analytics/connections.json.
That file holds no secrets, only references to them (secret_store specs)."""
from __future__ import annotations

from contextlib import nullcontext
import re

from . import connectors
from .connectors import ConnectorError
from .core import Core, observation
from .store import Store, DEFAULT_RETENTION_DAYS
from ..secret_store import get_secret
from ..util import atomic_write_json, now_iso, read_json


def _entity(sample: dict) -> str:
    d = ",".join(f"{k}={v}" for k, v in sorted(sample["dims"].items()))
    return sample["metric"] + (f"[{d}]" if d else "")


class Engine:
    def __init__(self, cfg: dict, paths: dict):
        self.cfg, self.paths = cfg, paths
        self.dir = paths["analytics"]
        self.cfile = self.dir / "connections.json"
        self.store = Store(self.dir / "metrics.db")
        self.core = Core(self.store, self.dir / "receipts.jsonl")

    # -- connection records -------------------------------------------------
    def _load(self) -> dict:
        return read_json(self.cfile, {"schema": "pcmcp.connections", "schema_version": 1, "connections": {}})

    def _save(self, d):
        atomic_write_json(self.cfile, d, mode=0o600)

    def list(self) -> list:
        return list(self._load()["connections"].values())

    def get(self, cid) -> dict:
        c = self._load()["connections"].get(cid)
        if not c:
            raise ConnectorError(f"no connection {cid!r}")
        return c

    def add(self, type_id: str, label: str, params: dict, secret: dict | None = None, env_secrets: dict | None = None,
            metrics: list | None = None) -> dict:
        con = connectors.get(type_id)
        con.validate(params)
        d = self._load()
        base = re.sub(r"[^a-z0-9]+", "-", f"{type_id}-{label}".lower()).strip("-")[:40] or type_id
        cid, n = base, 2
        while cid in d["connections"]:
            cid, n = f"{base}-{n}", n + 1
        rec = {"id": cid, "type": type_id, "label": label, "params": params, "secret": secret,
               "env_secrets": env_secrets or {}, "metrics": [], "enabled": True, "created_at": now_iso(),
               "last_collected": None, "last_status": None}
        known = {m["name"] for m in con.metrics(rec)}
        if metrics is not None:
            chosen = metrics
        elif hasattr(con, "default_metrics_for"):
            chosen = list(con.default_metrics_for(rec))
        else:
            chosen = list(getattr(con, "default_metrics", lambda: [])())
        bad = [m for m in chosen if m not in known]
        if bad:
            raise ConnectorError(f"unknown metrics for {type_id}: {', '.join(bad)}")
        rec["metrics"] = chosen
        d["connections"][cid] = rec
        self._save(d)
        return rec

    def set_secret_file(self, cid, value: str) -> None:
        """Save a key the owner typed on the local page into a private file and point the connection at it."""
        import os
        d = self._load()
        c = d["connections"].get(cid)
        if not c:
            raise ConnectorError(f"no connection {cid!r}")
        sdir = self.dir / "secrets"
        sdir.mkdir(parents=True, exist_ok=True)
        try:
            sdir.chmod(0o700)
        except OSError:
            pass
        path = sdir / f"{cid}.key"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(value)
        c["secret"] = {"type": "file", "path": str(path)}
        self._save(d)

    def available_metrics(self, cid) -> list:
        c = self.get(cid)
        sel = set(c["metrics"])
        return [{**m, "selected": m["name"] in sel} for m in connectors.get(c["type"]).metrics(c)]

    def select(self, cid, metrics: list) -> dict:
        d = self._load()
        c = d["connections"].get(cid)
        if not c:
            raise ConnectorError(f"no connection {cid!r}")
        known = {m["name"] for m in connectors.get(c["type"]).metrics(c)}
        bad = [m for m in metrics if m not in known]
        if bad:
            raise ConnectorError(f"unknown metrics: {', '.join(bad)}")
        c["metrics"] = sorted(set(metrics))
        self._save(d)
        return c

    def update_meta(self, cid, label=None, project=None) -> dict:
        """Rename a connection or move it to another project tab. Changes nothing else."""
        d = self._load()
        c = d["connections"].get(cid)
        if not c:
            raise ConnectorError(f"no connection {cid!r}")
        if label is not None:
            label = str(label).strip()
            if not label or len(label) > 80:
                raise ConnectorError("name must be 1 to 80 characters")
            c["label"] = label
        if project is not None:
            project = str(project).strip()
            if len(project) > 40 or any(ord(ch) < 32 for ch in project):
                raise ConnectorError("project tab name must be at most 40 characters")
            c.setdefault("params", {})
            if project:
                c["params"]["project"] = project
            else:
                c["params"].pop("project", None)
        self._save(d)
        return c

    def set_enabled(self, cid, on: bool) -> dict:
        """Pause/resume a watch: a paused connection keeps its config and stored history but is skipped by every collect."""
        d = self._load()
        c = d["connections"].get(cid)
        if not c:
            raise ConnectorError(f"no connection {cid!r}")
        c["enabled"] = bool(on)
        self._save(d)
        return c

    def remove(self, cid, purge=False) -> int:
        d = self._load()
        if cid not in d["connections"]:
            raise ConnectorError(f"no connection {cid!r}")
        del d["connections"][cid]
        self._save(d)
        return self.store.delete_connection(cid) if purge else 0

    # -- collecting ---------------------------------------------------------
    def collect(self, cid=None, lock=None) -> list:
        guard = lock if lock is not None else nullcontext()
        with guard:
            snapshot = list(self._load()["connections"].values())
        results = []
        updates = {}
        try:
            for c in snapshot:
                if cid and c["id"] != cid:
                    continue
                if not c["enabled"] or not c["metrics"]:
                    results.append({"connection": c["id"], "status": "skipped", "detail": "disabled or no metrics selected", "samples": 0})
                    continue
                secret, ctx = None, {}
                try:
                    ctx = {"cfg": self.cfg, "paths": self.paths}
                    if c.get("secret"):
                        secret = get_secret(c["secret"])
                        ctx["secret"] = secret
                    if c.get("env_secrets"):
                        ctx["env_secrets"] = {k: get_secret(v) for k, v in c["env_secrets"].items()}
                    self.core.redact = [secret, *ctx.get("env_secrets", {}).values()]
                    con = connectors.get(c["type"])
                    if con.kind == "state":
                        obs, complete = con.observe(c, ctx)
                        st = self.core.ingest(c["id"], obs, complete)
                        n = st["observed"] + (self.store.add(ctx["samples"]) if ctx.get("samples") else 0)
                    else:
                        samples = con.collect(c, c["metrics"], ctx)
                        n = self.store.add(samples)
                        self.core.ingest(c["id"], [observation(_entity(x), {"value": x["value"]}, x["ts"], "metric") for x in samples])
                    status, detail = "ok", ""
                    if ctx.get("warnings"):
                        if n == 0:
                            raise ConnectorError("; ".join(ctx["warnings"]))
                        status, detail = "partial", "; ".join(ctx["warnings"])
                except Exception as e:
                    n, status, detail = 0, "error", f"{type(e).__name__}: {e}"
                    for sec in [secret, *(ctx.get("env_secrets") or {}).values()]:
                        if sec:
                            detail = detail.replace(sec, "***")
                if status == "error":
                    self.core.source_failed(c["id"], detail)
                last_collected = now_iso()
                last_status = status if not detail else f"{status}: {detail[:400]}"
                updates[c["id"]] = (last_collected, last_status)
                results.append({"connection": c["id"], "status": status, "detail": detail[:400], "samples": n})
        finally:
            if updates:
                with guard:
                    d = self._load()
                    changed = False
                    for conn_id, (last_collected, last_status) in updates.items():
                        cur = d["connections"].get(conn_id)
                        if cur is not None:
                            cur["last_collected"] = last_collected
                            cur["last_status"] = last_status
                            changed = True
                    if changed:
                        self._save(d)
        self.store.prune(self.cfg.get("analytics", {}).get("retention_days", DEFAULT_RETENTION_DAYS))
        return results

    # -- reading ------------------------------------------------------------
    def summary(self, cid=None) -> dict:
        conns = {c["id"]: c for c in self.list()}
        return {"schema": "pcmcp.analytics_summary", "schema_version": 1, "generated_at": now_iso(),
                "connections": [{"id": c["id"], "type": c["type"], "label": c["label"], "metrics": c["metrics"],
                                 "last_collected": c["last_collected"], "last_status": c["last_status"]}
                                for c in conns.values() if not cid or c["id"] == cid],
                "latest": self.store.latest(cid)}

    def history(self, cid, metric, limit=100) -> list:
        self.get(cid)
        return self.store.history(cid, metric, limit)

    def close(self):
        self.store.close()
