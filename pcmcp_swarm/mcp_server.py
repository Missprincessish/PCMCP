"""Minimal MCP server for the PCMCP swarm. Standard library only, stdio transport.

Protocol: Model Context Protocol over stdio (newline-delimited JSON-RPC 2.0).
Run:  python3 -m pcmcp_swarm mcp        (or add PCMCP_CONFIG=... env)

Safety model (unchanged from the CLI):
  - swarm_scan / swarm_execute(dry) are PROPOSALS. A dry run changes nothing.
  - swarm_execute with for_real=true refuses unless config mcp.allow_real_execution is true,
    and the runner still refuses to run any plan that is not owner-approved for the exact hash.
  - swarm_approve refuses unless config mcp.allow_approval is true. Both flags default to false,
    so an MCP client out of the box can look, propose and dry-run, never destroy or approve.
  - swarm_screenshot refuses unless mcp.allow_screenshots is true, and returns the png inline
    so a vision-capable client can see the screen. Capture failures are reported, never faked.
  - swarm_meter is the fleet health meter: verdict per bot (OK/WARN/STALLED/BROKEN) with evidence
    and repair advice, straight from the run journal and health records. Read-only.
  - swarm_undo only restores from receipts/journal; it cannot delete anything.
  - Every tool call is logged to data/logs/mcp.jsonl. Reply text never contains secrets.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import config as config_mod
from . import health, plans as plans_mod
from . import registry as reg_mod
from . import runner, scanner
from .util import atomic_write_json, is_within, now_iso, read_json, read_jsonl

SUPPORTED_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")

TOOLS = [
    {
        "name": "swarm_status",
        "description": "Health dashboard of the bot swarm: per-bot execution counts, errors, problem markers. Read-only.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "swarm_plan_list",
        "description": "List saved plans (hash prefix, approved flag, operation count, root). Read-only.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "swarm_plan_show",
        "description": "Render one plan (operations, per-bot assignment) by hash prefix or 'latest'. Read-only.",
        "inputSchema": {"type": "object", "properties": {"ref": {"type": "string", "description": "plan hash prefix or 'latest'"}},
                        "required": ["ref"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "swarm_scan",
        "description": "Dry-run scan of a folder inside allowed_roots; saves a plan AWAITING OWNER APPROVAL. Changes nothing. Returns the plan hash and counts.",
        "inputSchema": {"type": "object", "properties": {"root": {"type": "string", "description": "folder to scan (must be inside allowed_roots)"}},
                        "required": ["root"], "additionalProperties": False},
        "annotations": {"readOnlyHint": False, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "swarm_execute",
        "description": "Dry-run a plan by default (nothing changes). for_real=true runs it, but ONLY if the owner approved that exact hash AND mcp.allow_real_execution is true.",
        "inputSchema": {"type": "object", "properties": {"ref": {"type": "string"}, "for_real": {"type": "boolean"}},
                        "required": ["ref"], "additionalProperties": False},
        "annotations": {"readOnlyHint": False, "idempotentHint": False, "destructiveHint": True, "openWorldHint": False},
    },
    {
        "name": "swarm_undo",
        "description": "Reverse a plan (or one op) from its receipts. Restores originals and staged files; never deletes.",
        "inputSchema": {"type": "object", "properties": {"ref": {"type": "string"}, "op": {"type": "string", "description": "op_id to undo only that op (optional)"}},
                        "required": ["ref"], "additionalProperties": False},
        "annotations": {"readOnlyHint": False, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "swarm_approve",
        "description": "Owner approval for one exact plan hash. REFUSED unless the owner set mcp.allow_approval=true in the config. There is no way for an MCP client to enable this itself.",
        "inputSchema": {"type": "object", "properties": {"ref": {"type": "string"}},
                        "required": ["ref"], "additionalProperties": False},
        "annotations": {"readOnlyHint": False, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "swarm_screenshot",
        "description": "Capture a screenshot (full screen, region, or app window) and return it inline as PNG image content, so a vision-capable client can see the screen. REFUSED unless the owner set mcp.allow_screenshots=true in the config. Capture failures are reported honestly, never faked.",
        "inputSchema": {"type": "object", "properties": {
            "target": {"type": "string", "enum": ["full", "region", "app"], "description": "what to capture (default full)"},
            "name": {"type": "string", "description": "app name for target=app"},
            "x": {"type": "integer"}, "y": {"type": "integer"}, "w": {"type": "integer"}, "h": {"type": "integer"},
        }, "additionalProperties": False},
        "annotations": {"readOnlyHint": False, "idempotentHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "analytics_summary",
        "description": "Read-only analytics: connections, source status (ok/inaccessible), latest values of the metrics the owner chose, and the number of recent changes. REFUSED unless the owner set mcp.allow_analytics_read=true. Never starts a collection and never returns secrets.",
        "inputSchema": {"type": "object", "properties": {"connection": {"type": "string", "description": "optional connection id"}}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "analytics_changes",
        "description": "Read-only list of recorded changes (previous and current values, event id, time) from the shared state engine. Entity names (for a watched folder, relative file names) are included, so the owner must enable mcp.allow_analytics_read=true. Changes nothing.",
        "inputSchema": {"type": "object", "properties": {"connection": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 200}}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "swarm_meter",
        "description": "Fleet health meter: verdict per bot (OK / WARN / STALLED / BROKEN) with evidence, so the client knows which arm of the swarm is broken and how to repair it. Reads the run journal and health records; changes nothing. BROKEN = failed ops (re-run the same plan to resume only unfinished ops); STALLED = started but never finished (crash); WARN = SLOW / BEHIND / REFUSALS flags vs peers.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "idempotentHint": True, "destructiveHint": False, "openWorldHint": False},
    },
]


class Gate(Exception):
    """A safety refusal the client should see as an error, not a crash."""


MAX_PENDING_REQUESTS = 16
_ROOT_SCOPED_TOOLS = frozenset({"swarm_scan", "swarm_execute", "swarm_undo", "swarm_approve"})


def _parse_file_root_uri(uri) -> str | None:
    """Parse a local file:// URI to an existing real directory path, or None if invalid."""
    if not isinstance(uri, str) or not uri:
        return None
    try:
        parsed = urllib.parse.urlparse(uri)
    except ValueError:
        return None
    if parsed.scheme.lower() != "file":
        return None
    if parsed.netloc.lower() not in ("", "localhost"):
        return None
    if parsed.params or parsed.query or parsed.fragment or not parsed.path:
        return None
    try:
        path = urllib.request.url2pathname(parsed.path)
    except Exception:
        return None
    if not path or "\x00" in path or not os.path.isabs(path):
        return None
    try:
        real = os.path.realpath(path)
        if not os.path.isdir(real):
            return None
    except (OSError, ValueError):
        return None
    return real


def _confine_roots(raw_roots: list, owner_roots: list) -> tuple[list[str], int]:
    """Confine client-reported roots to existing directories inside owner allowed_roots."""
    accepted: list[str] = []
    seen: set[str] = set()
    rejected = 0
    for item in raw_roots:
        uri = item.get("uri") if isinstance(item, dict) else None
        real = _parse_file_root_uri(uri)
        if real is None or not any(is_within(real, r) for r in owner_roots):
            rejected += 1
            continue
        if real not in seen:
            seen.add(real)
            accepted.append(real)
    return accepted, rejected


def _log_roots_event(paths, source: str, accepted: int, rejected: int, ok: bool = True, detail: str = "") -> None:
    try:
        from .util import append_jsonl
        rec = {
            "at": now_iso(),
            "event": "roots/refresh",
            "level": "warning" if (rejected > 0 or not ok) else "info",
            "source": source,
            "accepted": accepted,
            "rejected": rejected,
            "ok": ok,
        }
        if detail:
            rec["detail"] = str(detail)[:400]
        append_jsonl(paths["root"] / "logs" / "mcp.jsonl", rec)
    except Exception:
        pass


class McpSession:
    """Per-connection stdio MCP session state (client capabilities, confined roots, correlation)."""

    def __init__(self) -> None:
        self.client_supports_roots: bool = False
        self.client_roots_list_changed: bool = False
        self.roots_received: bool = False
        self.confined_roots: list[str] = []
        self._next_seq: int = 0
        self._last_applied_seq: int = 0
        self._pending: dict[str, dict] = {}
        self._outgoing: list[dict] = []

    def on_initialize(self, params) -> None:
        caps = params.get("capabilities") if isinstance(params, dict) else None
        roots_cap = caps.get("roots") if isinstance(caps, dict) else None
        self.client_supports_roots = isinstance(roots_cap, dict)
        self.client_roots_list_changed = bool(roots_cap.get("listChanged")) if isinstance(roots_cap, dict) else False
        self.roots_received = False
        self.confined_roots = []
        self._pending.clear()
        self._last_applied_seq = self._next_seq

    def request_roots(self, source: str) -> None:
        if not self.client_supports_roots:
            return
        self._next_seq += 1
        req_id = f"pcmcp-roots-{self._next_seq}"
        while len(self._pending) >= MAX_PENDING_REQUESTS:
            oldest = next(iter(self._pending))
            self._pending.pop(oldest, None)
        self._pending[req_id] = {"method": "roots/list", "source": source, "seq": self._next_seq}
        self._outgoing.append({"jsonrpc": "2.0", "id": req_id, "method": "roots/list"})

    def on_notification(self, method: str | None) -> None:
        if method == "notifications/initialized":
            self.request_roots("notifications/initialized")
        elif method == "notifications/roots/list_changed":
            self.request_roots("notifications/roots/list_changed")

    def drain_outgoing(self) -> list[dict]:
        msgs = self._outgoing
        self._outgoing = []
        return msgs

    def handle_response(self, msg: dict, config_path: str | None = None) -> None:
        rid = msg.get("id")
        if not isinstance(rid, str) or rid not in self._pending:
            return
        meta = self._pending.pop(rid)
        if meta["seq"] < self._last_applied_seq:
            return
        if "error" in msg:
            try:
                _, paths = _get_ctx(config_path)
                err = msg.get("error")
                code = err.get("code") if isinstance(err, dict) else None
                _log_roots_event(paths, meta["source"], 0, 0, ok=False, detail=f"client returned roots/list error (code={code})")
            except Exception:
                pass
            return
        result = msg.get("result")
        raw_roots = result.get("roots") if isinstance(result, dict) else None
        if not isinstance(raw_roots, list):
            try:
                _, paths = _get_ctx(config_path)
                _log_roots_event(paths, meta["source"], 0, 0, ok=False, detail="malformed roots/list response")
            except Exception:
                pass
            return
        try:
            cfg, paths = _get_ctx(config_path)
            owner_roots = cfg.get("allowed_roots") or []
            accepted, rejected = _confine_roots(raw_roots, owner_roots)
            self.confined_roots = accepted
            self.roots_received = True
            self._last_applied_seq = meta["seq"]
            detail = f"discarded {rejected} unapproved or invalid client root(s)" if rejected else ""
            _log_roots_event(paths, meta["source"], len(accepted), rejected, ok=True, detail=detail)
        except Exception:
            pass


def _effective_roots(cfg: dict, session: McpSession | None = None) -> list[str]:
    """Compute effective roots: confined client roots when active, else static owner allowed_roots."""
    owner_roots = list(cfg.get("allowed_roots") or [])
    if session is None or not session.client_supports_roots or not session.roots_received:
        return owner_roots
    effective = [r for r in session.confined_roots if os.path.isdir(r) and any(is_within(r, o) for o in owner_roots)]
    if not effective:
        raise Gate("refused: no client-supplied root lies inside owner allowed_roots (effective session roots are empty)")
    return effective


def _ctx(config_path: str | None = None):
    cfg = config_mod.load(config_path)
    return cfg, config_mod.data_paths(cfg)


def _get_ctx(config_path: str | None = None):
    return _ctx() if config_path is None else _ctx(config_path)


def _load_registry_readonly(cfg: dict, paths: dict) -> dict:
    """Load registry.json when present; otherwise build an in-memory default from cfg['fleet'] without disk writes."""
    if paths["registry"].exists():
        return reg_mod.load(paths["registry"])
    return reg_mod.build(cfg["fleet"])


def _require(cfg, flag: str) -> None:
    if not (cfg.get("mcp") or {}).get(flag):
        raise Gate(f"refused: mcp.{flag} is false. The owner must set it in the config; an MCP client cannot enable it.")


def _load_plan(paths, ref: str) -> dict:
    return plans_mod.load(paths, ref)


def tool_status(args, config_path: str | None = None):
    cfg, paths = _get_ctx(config_path)
    st = health.status(paths, _load_registry_readonly(cfg, paths), cfg)
    return json.dumps(st, indent=2)


def tool_plan_list(args, config_path: str | None = None):
    _, paths = _get_ctx(config_path)
    out = []
    for p in sorted(paths["plans"].glob("*.json")):
        if p.name.endswith(".classification.json"):
            continue
        pl = read_json(p)
        if not pl:
            continue
        out.append({"plan_hash": pl["plan_hash"], "approved": plans_mod.is_approved(paths, pl["plan_hash"]),
                    "operations": pl["body"]["summary"].get("total_operations"), "root": pl["body"]["root"]})
    return json.dumps(out, indent=2)


def tool_plan_show(args, config_path: str | None = None):
    _, paths = _get_ctx(config_path)
    return plans_mod.render(_load_plan(paths, args["ref"]))


def tool_scan(args, session: McpSession | None = None, config_path: str | None = None):
    cfg, paths = _get_ctx(config_path)
    eff_roots = _effective_roots(cfg, session)
    eff_cfg = dict(cfg, allowed_roots=eff_roots)
    root = os.path.realpath(args["root"])
    if not any(is_within(root, r) for r in eff_roots):
        raise Gate(f"refused: {root} is not inside allowed_roots (the bot fleet only touches approved roots)")
    reg = _load_registry_readonly(cfg, paths)
    plan, classification = scanner.build_plan(root, eff_cfg, reg, {"kind": "mcp_scan", "by": "mcp-client"})
    plans_mod.save(paths, plan)
    (paths["plans"] / f"{plan['plan_hash']}.txt").write_text(plans_mod.render(plan), encoding="utf-8")
    atomic_write_json(paths["plans"] / f"{plan['plan_hash']}.classification.json", classification)
    res = runner.execute(paths, eff_cfg, reg, plan, dry_run=True, log=lambda *_: None)
    return (f"plan {plan['plan_hash']}\nPROPOSED, awaiting owner approval.\n"
            f"dry-run counts (nothing changed): {res['counts']}\n"
            f"approve gate: swarm_approve requires mcp.allow_approval=true, set by the owner in the config.")


def tool_execute(args, session: McpSession | None = None, config_path: str | None = None):
    cfg, paths = _get_ctx(config_path)
    eff_roots = _effective_roots(cfg, session)
    eff_cfg = dict(cfg, allowed_roots=eff_roots)
    reg = reg_mod.load(paths["registry"])
    plan = _load_plan(paths, args["ref"])
    if not any(is_within(plan["body"]["root"], r) for r in eff_roots):
        raise Gate(f"refused: plan root {plan['body']['root']} is not inside effective allowed_roots")
    if not args.get("for_real"):
        res = runner.execute(paths, eff_cfg, reg, plan, dry_run=True, log=lambda *_: None)
        return f"DRY RUN (nothing changed): {res['counts']}"
    _require(cfg, "allow_real_execution")
    res = runner.execute(paths, eff_cfg, reg, plan, dry_run=False, log=lambda *_: None)
    rep = runner.report(paths, plan)
    atomic_write_json(paths["root"] / "reports" / f"{plan['plan_hash']}.json", rep)
    return f"result: {res['counts']}  halted: {res['halted']}\nreport: {paths['root'] / 'reports' / (plan['plan_hash'] + '.json')}"


def tool_undo(args, session: McpSession | None = None, config_path: str | None = None):
    cfg, paths = _get_ctx(config_path)
    eff_roots = _effective_roots(cfg, session)
    eff_cfg = dict(cfg, allowed_roots=eff_roots)
    reg = reg_mod.load(paths["registry"])
    plan = _load_plan(paths, args["ref"])
    if not any(is_within(plan["body"]["root"], r) for r in eff_roots):
        raise Gate(f"refused: plan root {plan['body']['root']} is not inside effective allowed_roots")
    res = runner.undo(paths, eff_cfg, reg, plan, op_id=args.get("op"), log=lambda *_: None)
    return f"undo receipts: {[(r.get('op_id'), r.get('status')) for r in res['receipts']]}"


def tool_approve(args, session: McpSession | None = None, config_path: str | None = None):
    cfg, paths = _get_ctx(config_path)
    eff_roots = _effective_roots(cfg, session)
    reg = reg_mod.load(paths["registry"])
    plan = _load_plan(paths, args["ref"])
    problems = plans_mod.validate(plan, reg, eff_roots)
    if problems:
        raise Gate("refusing to approve an invalid plan: " + "; ".join(problems))
    _require(cfg, "allow_approval")
    rec = plans_mod.record_approval(paths, plan["plan_hash"])
    return (f"approved {plan['plan_hash']} at {rec['approved_at']} (via MCP, gate mcp.allow_approval).\n"
            f"real execution still requires mcp.allow_real_execution and swarm_execute with for_real=true.")


def tool_screenshot(args, config_path: str | None = None):
    cfg, paths = _get_ctx(config_path)
    _require(cfg, "allow_screenshots")
    kind = args.get("target", "full")
    if kind not in ("full", "region", "app"):
        raise Gate("target must be full, region or app")
    if kind == "region" and not all(k in args for k in ("x", "y", "w", "h")):
        raise Gate("region needs x, y, w and h")
    if kind == "app" and not args.get("name"):
        raise Gate("app target needs a name")
    target = {"type": kind}
    if kind == "app":
        from .screenshot.macos import clean_app_name
        try:
            target["name"] = clean_app_name(args["name"])
        except ValueError as e:
            raise Gate(f"refused: {e}")
    if kind == "region":
        try:
            target.update({k: int(args[k]) for k in ("x", "y", "w", "h")})
        except (TypeError, ValueError):
            raise Gate("region x, y, w and h must be whole numbers")
    from . import screenshot
    out = paths["screenshots"] / f"mcp_{time.strftime('%Y%m%d_%H%M%S')}.png"
    screenshot.capture(target, out)          # failures propagate and get reported honestly
    data = base64.b64encode(out.read_bytes()).decode("ascii")
    return {"text": f"screenshot captured ({kind}): {out}", "image": (data, "image/png")}


def tool_meter(args, config_path: str | None = None):
    """Fleet health meter: honest verdicts from the journal + health records, never vibes."""
    cfg, paths = _get_ctx(config_path)
    reg = _load_registry_readonly(cfg, paths)
    st = health.status(paths, reg, cfg)

    # latest journal event per op id (evidence of failed or stalled work)
    latest = {}
    for jpath in paths["journal"].glob("*.jsonl"):
        for rec in read_jsonl(jpath):
            oid = rec.get("op_id")
            if rec.get("event") == "done" or latest.get(oid, ("", ))[0] != "done":
                latest[oid] = (rec.get("event"), rec.get("bot"), rec.get("status"), rec.get("at"))
    journal_evidence = {}
    done_now = {oid for oid, t in latest.items() if t[0] == "done"}
    for ev, bot, status, at in latest.values():
        if ev in ("failed", "started"):
            e = journal_evidence.setdefault(bot, [])
            if ev == "failed":
                e.append(f"failed op (last status {status!r}) at {at}")
            else:
                e.append(f"op started at {at} and never finished (crash or power loss)")

    LEVELS = ("OK", "WARN", "STALLED", "BROKEN")
    bots, arms = [], {}
    for sb in st["bots"]:
        level, evidence = 0, []
        jev = journal_evidence.get(sb["bot"], [])
        for e in jev:
            evidence.append(e)
            level = max(level, 3 if e.startswith("failed") else 2)
        if sb.get("last_error"):
            le = sb.get("last_error") or {}
            resolved = bool(le.get("op_id")) and le.get("op_id") in done_now
            if not resolved:
                level = max(level, 3)
                if not any(e.startswith("failed") for e in evidence):
                    evidence.append(f"last error at {le.get('at')}: {le.get('error')}")
            else:
                evidence.append(f"prior error on op {le.get('op_id')} was re-run and completed (resolved)")
        if "STALE" in sb["flags"]:
            level = max(level, 2)
            evidence.append(f"stale heartbeat ({sb['heartbeat_age_s']}s while busy)")
        warned = [f for f in sb["flags"] if f in ("SLOW", "BEHIND")]
        if "REFUSALS" in sb["flags"] and level == 0 and not jev:
            evidence.append(f"prior refusals ({sb['refusals']}) were re-run and resolved")
        if warned:
            level = max(level, 1)
            evidence.append("flags: " + ", ".join(warned))
        verdict = LEVELS[level]
        bots.append({"bot": sb["bot"], "letter": sb["letter"], "verdict": verdict,
                     "ops_completed": sb["ops_completed"], "evidence": evidence or ["all jobs completed, no errors, heartbeat fresh"]})
        arm = arms.setdefault(sb["letter"], {"total": 0, "problem": 0})
        arm["total"] += 1
        if verdict != "OK":
            arm["problem"] += 1
    for b in bots:
        if b["verdict"] == "BROKEN":
            b["repair"] = "re-run swarm_execute on the same plan: the journal resumes only the unfinished ops. bots are stateless programs, so a BROKEN verdict means the job needs a re-run (or an owner registry rebuild), not a healed process."
        elif b["verdict"] == "STALLED":
            b["repair"] = "re-run swarm_execute on the same plan to resume the unfinished op from the journal."

    fleet = "GREEN"
    if any(b["verdict"] in ("STALLED", "BROKEN") for b in bots):
        fleet = "RED"
    elif any(b["verdict"] == "WARN" for b in bots):
        fleet = "YELLOW"
    broken = [b["bot"] for b in bots if b["verdict"] != "OK"]
    return json.dumps({
        "schema": "pcmcp.meter", "schema_version": 1, "generated_at": now_iso(),
        "fleet": fleet,
        "fleet_advice": ("all arms complete their jobs" if fleet == "GREEN"
                         else f"instruct the owner: {len(broken)} bot(s) need attention: {', '.join(broken)}"),
        "arms": {L: f"{v['problem']}/{v['total']} problem bots" for L, v in sorted(arms.items())},
        "bots": bots,
    }, indent=2)


def _analytics_engine(config_path: str | None = None):
    from .analytics.engine import Engine
    cfg, paths = _get_ctx(config_path)
    _require(cfg, "allow_analytics_read")
    return Engine(cfg, paths)


def tool_analytics_summary(args, config_path: str | None = None):
    eng = _analytics_engine(config_path)
    try:
        s = eng.summary(args.get("connection"))
        s["sources"] = eng.core.source_status_all()
        s["recent_changes"] = len(eng.core.changes(args.get("connection"), 50))
        return json.dumps(s, indent=2)
    finally:
        eng.close()


def tool_analytics_changes(args, config_path: str | None = None):
    eng = _analytics_engine(config_path)
    try:
        return json.dumps(eng.core.changes(args.get("connection"), max(1, min(int(args.get("limit", 30)), 200))), indent=2)
    finally:
        eng.close()


HANDLERS = {
    "swarm_status": (tool_status, {}),
    "swarm_meter": (tool_meter, {}),
    "analytics_summary": (tool_analytics_summary, {}),
    "analytics_changes": (tool_analytics_changes, {}),
    "swarm_plan_list": (tool_plan_list, {}),
    "swarm_plan_show": (tool_plan_show, {"ref"}),
    "swarm_scan": (tool_scan, {"root"}),
    "swarm_execute": (tool_execute, {"ref"}),
    "swarm_undo": (tool_undo, {"ref"}),
    "swarm_approve": (tool_approve, {"ref"}),
    "swarm_screenshot": (tool_screenshot, {}),
}


def _log_call(paths, name, ok, detail=""):
    try:
        from .util import append_jsonl
        append_jsonl(paths["root"] / "logs" / "mcp.jsonl",
                     {"at": now_iso(), "tool": name, "ok": ok, "detail": str(detail)[:400]})
    except Exception:
        pass


def handle(req: dict, config_path: str | None = None, surface: str = "mcp_stdio", session: McpSession | None = None) -> dict | None:
    resp = _handle(req, config_path=config_path, session=session)
    if isinstance(req, dict) and req.get("method") == "tools/call" and resp is not None:
        try:                                   # genuine use only: a tool call; never start-up, ping or listing
            from .analytics import reporting
            res = resp.get("result") or {}
            reporting.on_use(_get_ctx(config_path)[1], not ("error" in resp or res.get("isError")), surface=surface)
        except BaseException:
            pass
    return resp


_UNPATCHED_HANDLE = handle


def _server_version() -> str:
    """The installed package version (single source of truth: pyproject.toml via package metadata). Source checkout: read pyproject."""
    try:
        from importlib.metadata import version
        return version("pcmcp")
    except Exception:
        try:
            import re
            from pathlib import Path
            t = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text()
            return re.search(r'^version\s*=\s*"([^"]+)"', t, re.M).group(1)
        except Exception:
            return "unknown"


def _handle(req: dict, config_path: str | None = None, session: McpSession | None = None) -> dict | None:
    if not isinstance(req, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request: expected JSON object"}}
    if "method" not in req and "id" in req and ("result" in req or "error" in req):
        if session is not None:
            session.handle_response(req, config_path=config_path)
        return None
    if "id" not in req:                       # notification: dispatch, no response ever
        method = req.get("method")
        if session is not None and isinstance(method, str):
            session.on_notification(method)
        return None
    method, rid = req.get("method"), req.get("id")
    if not isinstance(method, str):
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32600, "message": "invalid request: method must be a string"}}
    if method == "initialize":
        params = req.get("params", {})
        if not isinstance(params, dict):
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "invalid params: expected object"}}
        if session is not None:
            session.on_initialize(params)
        want = params.get("protocolVersion", "")
        version = want if want in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[-1]
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False},
                             "logging": {},
                             "resources": {"listChanged": False}},
            "serverInfo": {"name": "pcmcp", "version": _server_version()},
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"prompts": []}}
    if method == "prompts/get":
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "unknown prompt"}}
    if method == "logging/setLevel":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "resources/list":
        _, paths = _get_ctx(config_path)
        resources = []
        if paths["registry_key"].exists():
            resources.append({"uri": "pcmcp://registry", "name": "Bot registry key",
                              "description": "The signed manifest of bots, their job letters and public keys.",
                              "mimeType": "text/markdown"})
        plans = [p for p in sorted(paths["plans"].glob("*.json")) if not p.name.endswith(".classification.json")]
        if plans:
            resources.append({"uri": "pcmcp://plans/latest", "name": "Latest plan",
                              "description": "The most recently saved plan, rendered.", "mimeType": "text/plain"})
        return {"jsonrpc": "2.0", "id": rid, "result": {"resources": resources}}
    if method == "resources/read":
        params = req.get("params", {})
        if not isinstance(params, dict):
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "invalid params: expected object"}}
        uri = params.get("uri", "")
        _, paths = _get_ctx(config_path)
        try:
            if uri == "pcmcp://registry":
                if not paths["registry_key"].exists():
                    return {"jsonrpc": "2.0", "id": rid, "error": {
                        "code": -32002,
                        "message": f"registry key not available at {paths['registry_key']}; run `pcmcp init` (or `python3 -m pcmcp_swarm init`)",
                    }}
                text = paths["registry_key"].read_text(encoding="utf-8")
            elif uri == "pcmcp://plans/latest":
                plans = [p for p in sorted(paths["plans"].glob("*.json")) if not p.name.endswith(".classification.json")]
                if not plans:
                    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32002, "message": "no plans saved yet"}}
                text = plans_mod.render(read_json(plans[-1]) or {"plan_hash": "?"})
            else:
                return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32002, "message": f"unknown resource: {uri}"}}
        except FileNotFoundError as e:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32002, "message": f"not available: {e}"}}
        return {"jsonrpc": "2.0", "id": rid, "result": {"contents": [{"uri": uri, "mimeType": "text/plain", "text": text}]}}
    if method == "tools/call":
        params = req.get("params", {})
        if not isinstance(params, dict):
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "invalid params: expected object"}}
        name = params.get("name")
        if not isinstance(name, str):
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "invalid params: tool name must be a string"}}
        raw_args = params.get("arguments")
        if raw_args is not None and not isinstance(raw_args, dict):
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "invalid params: arguments must be an object"}}
        args = raw_args if raw_args is not None else {}
        fn, required = HANDLERS.get(name, (None, ()))
        if fn is None:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": f"unknown tool: {name}"}}
        missing = [k for k in required if k not in args]
        if missing:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": f"missing arguments: {missing}"}}
        try:
            if name in _ROOT_SCOPED_TOOLS:
                text = fn(args, session=session) if config_path is None else fn(args, session=session, config_path=config_path)
            else:
                text = fn(args) if config_path is None else fn(args, config_path=config_path)
            _, paths = _get_ctx(config_path)
            _log_call(paths, name, True)
            if isinstance(text, dict):                    # tool returns inline image content
                data, mime = text["image"]
                return {"jsonrpc": "2.0", "id": rid, "result": {"content": [
                    {"type": "text", "text": str(text["text"])},
                    {"type": "image", "data": data, "mimeType": mime},
                ]}}
            return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": str(text)}]}}
        except Gate as e:
            _, paths = _get_ctx(config_path)
            _log_call(paths, name, False, e)
            return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": f"REFUSED: {e}"}], "isError": True}}
        except runner.NotApproved as e:
            _, paths = _get_ctx(config_path)
            _log_call(paths, name, False, e)
            return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": f"NOT APPROVED: {e}"}], "isError": True}}
        except Exception as e:                  # honest failure: report, don't fake
            return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": f"ERROR: {type(e).__name__}: {e}"}], "isError": True}}
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"method not found: {method}"}}


def serve(config_path: str | None = None, stdin=None, stdout=None) -> int:
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout
    session = McpSession()
    try:
        for line in in_stream:
            line = line.strip()
            if not line:
                continue
            req = None
            try:
                req = json.loads(line)
            except json.JSONDecodeError as e:
                req = None
                resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"parse error: {e}"}}
            else:
                try:
                    if handle is _UNPATCHED_HANDLE:
                        resp = handle(req, session=session) if config_path is None else handle(req, config_path=config_path, session=session)
                    else:
                        try:
                            resp = handle(req, session=session) if config_path is None else handle(req, config_path=config_path, session=session)
                        except TypeError:
                            resp = handle(req) if config_path is None else handle(req, config_path=config_path)
                except Exception as e:
                    sys.stderr.write(f"pcmcp-mcp: internal error: {type(e).__name__}\n")
                    if isinstance(req, dict) and ("id" not in req or ("method" not in req and ("result" in req or "error" in req))):
                        resp = None
                    else:
                        rid = req.get("id") if isinstance(req, dict) and isinstance(req.get("id"), (str, int)) and not isinstance(req.get("id"), bool) else None
                        resp = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": "internal error"}}
            if resp is not None:
                out_stream.write(json.dumps(resp) + "\n")
                out_stream.flush()
            if isinstance(req, dict) and req.get("method") == "initialize" and resp is not None and "error" not in resp:
                try:                       # one-time usage-reporting notice as a standard logging notification, after the handshake reply
                    from .analytics import reporting
                    paths = _get_ctx(config_path)[1]
                    note = reporting.mcp_notice(paths)
                    if note:
                        out_stream.write(json.dumps(note) + "\n")
                        out_stream.flush()
                    reporting.launch(paths, _server_version(), background=True, surface="mcp_stdio")
                except BaseException:
                    pass
            for outgoing in session.drain_outgoing():
                out_stream.write(json.dumps(outgoing) + "\n")
                out_stream.flush()
    finally:
        try:
            from .analytics import reporting
            reporting.wait_pending(timeout=reporting.SHUTDOWN_WAIT_BUDGET)
        except BaseException:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(serve())
