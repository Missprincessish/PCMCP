"""The shared analytics format every connector translates into.

A sample is one number about one thing at one time:
  {"schema": "pcmcp.metric", "schema_version": 1, "connection": "<id>", "source": "<connector type>",
   "metric": "disk.free_bytes", "value": 123.0, "unit": "bytes", "kind": "gauge|counter",
   "ts": "<UTC ISO>", "dims": {"window_days": "14"}}
Values are numbers only. No file names, text or raw API responses are stored.
"""
from __future__ import annotations

import math
import re

from . import SCHEMA, SCHEMA_VERSION
from ..util import now_iso

KINDS = ("gauge", "counter")
_NAME = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)*$")
MAX_DIMS = 6


class MetricError(ValueError):
    pass


def make_sample(connection: str, source: str, metric: str, value, unit: str = "", kind: str = "gauge",
                dims: dict | None = None, ts: str | None = None) -> dict:
    if not isinstance(metric, str) or not _NAME.match(metric) or len(metric) > 80:
        raise MetricError(f"bad metric name {metric!r}")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (isinstance(value, float) and not math.isfinite(value)):
        raise MetricError(f"metric {metric}: value must be a finite number, got {type(value).__name__}")
    if kind not in KINDS:
        raise MetricError(f"metric {metric}: kind must be one of {KINDS}")
    d = {}
    for k, v in (dims or {}).items():
        if len(d) >= MAX_DIMS:
            raise MetricError(f"metric {metric}: more than {MAX_DIMS} dims")
        d[str(k)[:40]] = str(v)[:80]
    return {"schema": SCHEMA, "schema_version": SCHEMA_VERSION, "connection": connection, "source": source,
            "metric": metric, "value": value, "unit": str(unit)[:20], "kind": kind, "ts": ts or now_iso(), "dims": d}
