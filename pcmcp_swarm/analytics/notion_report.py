"""Optional reporting to a Notion workspace the OWNER authorizes. Prepared adapter, NOT connected to anything.

plan_rows() turns the engine's numeric metric states into rows with stable keys (so re-publishing updates
rather than duplicates). File entities and anything not explicitly numeric-metric are never included: raw
sensitive events stay local unless the owner exports them. publish() needs a client object supplied by the
caller (a future, owner-authorized Notion client); there is no default client and this build never calls Notion.
Notion trouble can never lose local records or stop collection: publish() reports failures and changes nothing local.
"""
from __future__ import annotations

import time

PROPOSED_DATABASES = {   # from the spec's suggested schema: proposed, not created anywhere
    "Metrics": ["Key", "Period", "Metric", "Value", "Source", "Observed"],
}


def plan_rows(engine, source=None) -> list:
    rows = []
    for src in ([source] if source else [c["id"] for c in engine.list()]):
        for st in engine.core.states(src):
            if st["status"] != "present" or "value" not in st["fields"] or not isinstance(st["fields"]["value"], (int, float)):
                continue
            ent = st["entity"]
            metric, _, rest = ent.partition("[")
            rows.append({"Key": f"{src}|{ent}", "Period": rest.rstrip("]") or "latest", "Metric": metric,
                         "Value": st["fields"]["value"], "Source": src, "Observed": st["observed_at"]})
    return rows


def publish(rows: list, client, retries=2, pause=0.0) -> dict:
    """client.upsert(database, key, row) -> None, raises on failure. Returns per-row results; never raises."""
    done, failed = 0, []
    for r in rows:
        for attempt in range(retries + 1):
            try:
                client.upsert("Metrics", r["Key"], r)
                done += 1
                break
            except Exception as e:                       # keep going: one bad row must not block the rest
                if attempt == retries:
                    failed.append({"key": r["Key"], "error": f"{type(e).__name__}"})
                elif pause:
                    time.sleep(pause)
    return {"published": done, "failed": failed}
