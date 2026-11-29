"""Local computer + PCMCP's own bot health. Reads only: disk usage, load average, memory (Linux /proc),
and the health counters PCMCP already keeps. No file names or contents are read."""
from __future__ import annotations

import os
import shutil

from . import Connector, ConnectorError, make_sample, register

_CATALOG = [
    {"name": "disk.free_bytes", "unit": "bytes", "kind": "gauge", "description": "Free space on the chosen path"},
    {"name": "disk.used_percent", "unit": "percent", "kind": "gauge", "description": "Used space on the chosen path"},
    {"name": "cpu.load_1m", "unit": "load", "kind": "gauge", "description": "1-minute load average (not on Windows)"},
    {"name": "memory.available_bytes", "unit": "bytes", "kind": "gauge", "description": "Available memory (Linux only for now)"},
    {"name": "pcmcp.bots_ops_total", "unit": "ops", "kind": "counter", "description": "Operations completed by all PCMCP bots"},
    {"name": "pcmcp.bots_errors_total", "unit": "errors", "kind": "counter", "description": "Errors across PCMCP bots"},
    {"name": "pcmcp.bots_problem_count", "unit": "bots", "kind": "gauge", "description": "Bots currently flagged by the health dashboard"},
]


@register
class Local(Connector):
    type_id = "local"
    title = "This computer + PCMCP bot health"
    auth = "none"

    def metrics(self, conn):
        return list(_CATALOG)

    def validate(self, params):
        p = params.get("path")
        if p is not None and not os.path.isdir(os.path.expanduser(p)):
            raise ConnectorError(f"path is not a folder: {p}")

    def collect(self, conn, selected, ctx):
        path = os.path.expanduser(conn["params"].get("path") or "~")
        out, cid = [], conn["id"]
        want = set(selected)
        if want & {"disk.free_bytes", "disk.used_percent"}:
            u = shutil.disk_usage(path)
            if "disk.free_bytes" in want:
                out.append(make_sample(cid, "local", "disk.free_bytes", u.free, "bytes"))
            if "disk.used_percent" in want:
                out.append(make_sample(cid, "local", "disk.used_percent", round(u.used / u.total * 100, 2), "percent"))
        if "cpu.load_1m" in want and hasattr(os, "getloadavg"):
            out.append(make_sample(cid, "local", "cpu.load_1m", round(os.getloadavg()[0], 3), "load"))
        if "memory.available_bytes" in want:
            try:
                for line in open("/proc/meminfo", encoding="utf-8"):
                    if line.startswith("MemAvailable:"):
                        out.append(make_sample(cid, "local", "memory.available_bytes", int(line.split()[1]) * 1024, "bytes"))
                        break
            except OSError:
                pass
        if want & {"pcmcp.bots_ops_total", "pcmcp.bots_errors_total", "pcmcp.bots_problem_count"}:
            from ... import health, registry as reg
            paths, cfg = ctx["paths"], ctx["cfg"]
            r = reg.load(paths["registry"]) if paths["registry"].exists() else None
            if r:
                st = health.status(paths, r, cfg)
                if "pcmcp.bots_ops_total" in want:
                    out.append(make_sample(cid, "local", "pcmcp.bots_ops_total", sum(b["ops_completed"] for b in st["bots"]), "ops", "counter"))
                if "pcmcp.bots_errors_total" in want:
                    out.append(make_sample(cid, "local", "pcmcp.bots_errors_total", sum(b["errors"] for b in st["bots"]), "errors", "counter"))
                if "pcmcp.bots_problem_count" in want:
                    out.append(make_sample(cid, "local", "pcmcp.bots_problem_count", len(st["problem_bots"]), "bots"))
        return out
