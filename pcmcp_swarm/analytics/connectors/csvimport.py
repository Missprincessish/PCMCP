"""Import a CSV export you downloaded yourself (Google Ads, TikTok Ads, LinkedIn, Pinterest, Shopify, Gumroad, Etsy,
a spreadsheet...). Works with any platform that can export a report, with no keys and no sign-in.

Reads ONE local .csv file the owner chose (re-read on every Read now, so exporting again to the same file updates it).
Finds the header row (exports often have title lines above it), a date column (Day, Date, Week, Month...) and every
column whose values are numbers ($1,234.50, 12%, 3.4K are understood). Each number becomes a daily value for that
column. Rows without a readable date are skipped and counted. Nothing is guessed: a column with no numbers is ignored.
"""
from __future__ import annotations

import csv
import io
import os
import re
from datetime import datetime

from . import Connector, ConnectorError, make_sample, register
from .filewatch import normalize_folder

MAX_BYTES = 20_000_000
_DATE_COL = re.compile(r"^(day|date|week|month|period|reporting starts|date start|created|order date|day of|time)\b", re.I)
_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%d/%m/%Y", "%Y/%m/%d", "%b %d, %Y", "%d %b %Y", "%B %d, %Y", "%Y-%m", "%Y%m%d", "%a, %b %d, %Y")
KINDS = {"ads": "Advertising", "business": "Business", "social": "Social", "other": "Other"}


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:40] or "value"


def parse_number(s):
    t = str(s or "").strip().replace(" ", "")
    if not t or t in ("--", "-", "—", "N/A", "n/a"):
        return None
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()").replace(",", "")
    t = re.sub(r"^[^\d\-.]+", "", t)                 # currency symbols / codes in front
    t = re.sub(r"\s*[A-Z]{3}$", "", t)                 # currency code at the end
    mult = 1
    if t[-1:] in "kKmMbB" and re.match(r"^-?[\d.]+[kKmMbB]$", t):
        mult = {"k": 1e3, "m": 1e6, "b": 1e9}[t[-1].lower()]; t = t[:-1]
    t = t.rstrip("%")
    try:
        v = float(t) * mult
    except ValueError:
        return None
    return -v if neg else v


def parse_day(s):
    t = str(s or "").strip()
    t = re.split(r"\s+[-–]\s+", t)[0]            # "2026-11-01 - 2026-11-07" -> start of the range
    for f in _FORMATS:
        try:
            return datetime.strptime(t, f).strftime("%Y-%m-%d")
        except ValueError:
            pass
    m = re.match(r"^(\d{4}-\d{2}-\d{2})[T ]", t)
    return m.group(1) if m else None


def read_table(path: str):
    try:
        if os.path.getsize(path) > MAX_BYTES:
            raise ConnectorError("the file is over 20 MB; export a shorter date range")
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as e:
        raise ConnectorError(f"could not open {path}: {e.strerror}") from None
    for enc in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ConnectorError("the file is not readable text (is it really a .csv?)")
    sample = text[:5000]
    delim = "\t" if sample.count("\t") > sample.count(",") else (";" if sample.count(";") > sample.count(",") else ",")
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    for i, r in enumerate(rows[:30]):                     # header = first row with a date-like column and 2+ cells
        cells = [c.strip() for c in r]
        if sum(1 for c in cells if c) >= 2 and any(_DATE_COL.match(c) for c in cells):
            return cells, rows[i + 1:]
    raise ConnectorError("no date column found. The export needs a column named Day, Date, Week or Month (choose 'by day' when exporting)")


@register
class CsvImport(Connector):
    type_id = "csv"
    title = "Import a CSV export (any ads, social or sales platform)"
    auth = "none"

    def validate(self, params):
        p = normalize_folder(params.get("file"))
        if not p:
            raise ConnectorError("type or paste the path of the .csv file, for example ~/Downloads/campaign-report.csv")
        if not os.path.isfile(p):
            raise ConnectorError(f"{p} is not a file. Export the report as CSV first, then paste its path")
        if not p.lower().endswith((".csv", ".tsv")):
            # only spreadsheet exports: a paired page can never point this at other files (keys, documents...)
            raise ConnectorError("only .csv or .tsv files can be imported. Export the report as CSV")
        params["file"] = p
        k = params.setdefault("kind", "other")
        if k not in KINDS:
            raise ConnectorError("kind must be ads, business, social or other")
        read_table(p)                                       # say now if it can't be used

    def metrics(self, conn):
        try:
            head, rows = read_table(conn["params"]["file"])
        except (ConnectorError, KeyError):
            return []
        di = next(i for i, c in enumerate(head) if _DATE_COL.match(c))
        out = []
        for i, c in enumerate(head):
            if i == di or not c:
                continue
            if any(parse_number(r[i]) is not None for r in rows[:200] if len(r) > i):
                out.append({"name": "csv." + slug(c), "unit": "", "kind": "gauge", "description": f"column '{c}' per day"})
        return out

    def default_metrics_for(self, conn):
        return [m["name"] for m in self.metrics(conn)]       # every number column; the owner can untick some

    def collect(self, conn, selected, ctx):
        if not str(conn["params"]["file"]).lower().endswith((".csv", ".tsv")):
            raise ConnectorError("only .csv or .tsv files can be imported")
        head, rows = read_table(conn["params"]["file"])
        di = next(i for i, c in enumerate(head) if _DATE_COL.match(c))
        cols = {("csv." + slug(c)): i for i, c in enumerate(head) if i != di and c}
        per, skipped = {}, 0
        for r in rows:
            if len(r) <= di:
                continue
            day = parse_day(r[di])
            if not day:
                if any(x.strip() for x in r):
                    skipped += 1                             # totals rows, notes...
                continue
            for m in selected:
                i = cols.get(m)
                if i is None or i >= len(r):
                    continue
                v = parse_number(r[i])
                if v is not None:
                    per[(m, day)] = per.get((m, day), 0) + v     # several campaigns on one day are added up
        out = [make_sample(conn["id"], "csv", m, round(v, 4), "", "gauge", {"day": day, "kind": conn["params"].get("kind", "other")}, ts=day + "T00:00:00.000000Z")
               for (m, day), v in sorted(per.items())]
        if skipped:
            ctx.setdefault("warnings", []).append(f"{skipped} row(s) without a readable date were skipped (totals or notes)")
        if not out:
            raise ConnectorError("no numbers found for the chosen columns on rows with a date")
        return out
