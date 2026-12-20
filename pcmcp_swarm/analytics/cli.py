"""`pcmcp analytics <command>`: the Add Connection / choose metrics / collect / read flow."""
from __future__ import annotations

import json
import sys

from . import connectors, telemetry
from .connectors import ConnectorError
from .connectors.mcp_client import PRESETS
from .engine import Engine
from .. import config as config_mod


def _version():
    try:
        from importlib.metadata import version
        return version("pcmcp")
    except Exception:
        return "0.0"


def _engine(args):
    cfg = config_mod.load(args.config)
    return Engine(cfg, config_mod.data_paths(cfg)), cfg


def _secret_spec(s):
    """--secret env:NAME | file:/path | keychain:SERVICE[:ACCOUNT]"""
    if not s:
        return None
    kind, _, rest = s.partition(":")
    if kind == "env":
        return {"type": "env", "name": rest}
    if kind == "file":
        return {"type": "file", "path": rest}
    if kind == "keychain":
        svc, _, acct = rest.partition(":")
        return {"type": "keychain", "service": svc, "account": acct}
    raise ValueError("--secret must be env:NAME, file:PATH or keychain:SERVICE[:ACCOUNT]")


def _out(args, obj, text):
    print(json.dumps(obj, indent=2) if getattr(args, "json", False) else text)


def cmd_connectors(args):
    rows = [{"type": c.type_id, "title": c.title, "auth": c.auth, "available": c.available} for c in connectors.all_types()]
    _out(args, {"connectors": rows, "mcp_presets": {k: {"argv": v["argv"], "source": v["source"], "note": v["note"]} for k, v in PRESETS.items()}},
         "\n".join(f"{r['type']:<9}{r['title']:<44}auth: {r['auth']}" for r in rows)
         + "\n\nMCP launch presets (owner picks the tool and mapping): " + ", ".join(PRESETS))


def cmd_add(args):
    eng, _ = _engine(args)
    try:
        params = json.loads(args.params) if args.params else {}
        if args.type == "mcp" and args.preset:
            pre = PRESETS[args.preset]
            params = {"argv": pre["argv"], "env_pass": pre["env_pass"], **params}
        env_secrets = {}
        for item in args.env_secret or []:
            k, _, spec = item.partition("=")
            env_secrets[k] = _secret_spec(spec)
        rec = eng.add(args.type, args.label, params, _secret_spec(args.secret), env_secrets, args.metric or None)
        _out(args, rec, f"added {rec['id']}. Choose metrics:  pcmcp analytics metrics {rec['id']}  then  pcmcp analytics select {rec['id']} <metric> ...")
    finally:
        eng.close()


def cmd_metrics(args):
    eng, _ = _engine(args)
    try:
        ms = eng.available_metrics(args.connection)
        _out(args, ms, "\n".join(f"[{'x' if m['selected'] else ' '}] {m['name']:<42}{m['unit']:<12}{m['description']}" for m in ms))
    finally:
        eng.close()


def cmd_select(args):
    eng, _ = _engine(args)
    try:
        c = eng.select(args.connection, args.metrics)
        _out(args, c, f"{c['id']} now tracks {len(c['metrics'])} metric(s)")
    finally:
        eng.close()


def cmd_list(args):
    eng, _ = _engine(args)
    try:
        cs = eng.list()
        _out(args, cs, "\n".join(f"{c['id']:<34}{c['type']:<9}{len(c['metrics'])} metrics  last: {c['last_status'] or 'never collected'}" for c in cs) or "no connections yet: pcmcp analytics add --help")
    finally:
        eng.close()


def cmd_collect(args):
    eng, _ = _engine(args)
    try:
        r = eng.collect(args.connection)
        _out(args, r, "\n".join(f"{x['connection']:<34}{x['status']:<8}{x['samples']} samples {x['detail']}" for x in r) or "no connections")
    finally:
        eng.close()


def cmd_show(args):
    eng, _ = _engine(args)
    try:
        s = eng.summary(args.connection)
        lines = [f"{x['connection']:<30}{x['metric']:<40}{x['value']:>14,.2f} {x['unit']}  {x['ts'][:10]}"
                 + (f"  {x['dims']}" if x["dims"] else "") for x in s["latest"]]
        _out(args, s, "\n".join(lines) or "nothing collected yet: pcmcp analytics collect")
    finally:
        eng.close()


def cmd_history(args):
    eng, _ = _engine(args)
    try:
        h = eng.history(args.connection, args.metric, args.limit)
        _out(args, h, "\n".join(f"{x['ts'][:19]}  {x['value']:>14,.2f} {x['unit']}  {x['dims']}" for x in h))
    finally:
        eng.close()


def cmd_remove(args):
    eng, _ = _engine(args)
    try:
        n = eng.remove(args.connection, args.purge)
        print(f"removed {args.connection}" + (f" and deleted {n} stored samples" if args.purge else " (stored samples kept; add --purge to delete them)"))
    finally:
        eng.close()


def cmd_rule(args):
    eng, _ = _engine(args)
    try:
        if args.action == "add":
            spec = {"id": args.id, "source": args.source, "comparison": args.comparison, "entity": args.entity,
                    "field": args.field, "threshold": args.threshold}
            r = eng.core.add_rule(spec)
            _out(args, r, f"rule {r['id']} saved (alerts are written to receipts; no action is ever run)")
        elif args.action == "remove":
            print("removed" if eng.core.remove_rule(args.id) else "no such rule")
        else:
            rs = eng.core.rules()
            _out(args, rs, "\n".join(f"{r['id']:<20}{r['source']:<30}{r['comparison']} {r['field'] or ''} {r['threshold'] if r['threshold'] is not None else ''}" for r in rs) or "no rules")
    finally:
        eng.close()


def cmd_changes(args):
    eng, _ = _engine(args)
    try:
        ch = eng.core.changes(args.source, args.limit)
        _out(args, ch, "\n".join(f"{c['observed_at'][:19]}  {c['source']:<26}{c['type']:<8}{c['entity']}  {c['previous']} -> {c['current']}" for c in ch) or "no changes recorded")
    finally:
        eng.close()


def cmd_sources(args):
    eng, _ = _engine(args)
    try:
        ss = eng.core.source_status_all()
        _out(args, ss, "\n".join(f"{x['source']:<30}{x['status']:<13}last ok: {x['last_ok'] or 'never'}  {x['last_error'] or ''}" for x in ss) or "no sources observed yet")
    finally:
        eng.close()


def cmd_receipts(args):
    from ..util import read_jsonl
    eng, _ = _engine(args)
    try:
        rs = read_jsonl(eng.dir / "receipts.jsonl")[-args.limit:]
        _out(args, rs, "\n".join(f"{r['at'][:19]}  {r['kind']:<20}{r['source']}  " + json.dumps({k: v for k, v in r.items() if k not in ('schema', 'schema_version', 'kind', 'source', 'at')}, sort_keys=True)[:160] for r in rs))
    finally:
        eng.close()


def cmd_report(args):
    from . import notion_report
    eng, _ = _engine(args)
    try:
        rows = notion_report.plan_rows(eng, args.source)
        _out(args, {"destination": None, "would_publish": rows},
             f"{len(rows)} row(s) would go to a Notion 'Metrics' database. Nothing is sent: no Notion destination is connected in this build.\n"
             + "\n".join(f"  {r['Metric']:<40}{r['Period']:<30}{r['Value']}" for r in rows[:40]))
    finally:
        eng.close()


def cmd_adoption(args):
    from . import adoption
    eng, _ = _engine(args)
    try:
        rep = adoption.build(eng)
        _out(args, rep, adoption.render(rep))
    finally:
        eng.close()


def _api_settings(cfg, args):
    a = (cfg.get("analytics") or {}).get("api") or {}
    return (args.port or a.get("port") or 8765, list(args.origin or []), bool(args.allow_manage or a.get("allow_manage")))


def cmd_serve(args):
    from . import api
    cfg = config_mod.load(args.config)
    port, origins, manage = _api_settings(cfg, args)
    api.serve(cfg, config_mod.data_paths(cfg), port, origins, manage, auto_collect_hours=getattr(args, 'auto_collect', 6),
              replace=getattr(args, "replace", False), app_session=getattr(args, "app_session", False))


def cmd_app_info(args):
    """For the PCMCP app: where this PCMCP keeps the app session file. Paths only, no secrets."""
    cfg = config_mod.load(args.config)
    p = config_mod.data_paths(cfg)
    print(json.dumps({"session_file": str(p["analytics"] / "app-session.json"), "data_dir": str(p["analytics"])}))


def cmd_service_plist(args):
    """PRINT (never install) a macOS LaunchAgent so the local API starts at login with no Terminal window."""
    import plistlib
    import sys as _sys
    cfg = config_mod.load(args.config)
    port, origins, manage = _api_settings(cfg, args)
    paths = config_mod.data_paths(cfg)
    argv = [_sys.executable, "-m", "pcmcp_swarm", "analytics", "serve", "--port", str(port)]
    for o in origins:
        argv += ["--origin", o]
    if manage:
        argv.append("--allow-manage")
    plist = {"Label": "io.pcmcp.analytics", "ProgramArguments": argv, "RunAtLoad": True, "KeepAlive": True,
             "StandardOutPath": str(paths["analytics"] / "serve.log"), "StandardErrorPath": str(paths["analytics"] / "serve.log")}
    if args.config or __import__("os").environ.get("PCMCP_CONFIG"):
        # an isolated install keeps its own config + data folder; the LaunchAgent must point at it, not at ~/.pcmcp
        plist["EnvironmentVariables"] = {"PCMCP_CONFIG": str(config_mod.config_path(args.config).resolve())}
    xml = plistlib.dumps(plist).decode()
    msg = ("# Nothing was installed. To start at login on a Mac, save this as ~/Library/LaunchAgents/io.pcmcp.analytics.plist\n"
           "# and load it with: launchctl load ~/Library/LaunchAgents/io.pcmcp.analytics.plist  (unload to stop).\n"
           "# The log holds startup text only. The owner token is never printed when output is not a terminal; apps pair with the Allow button.\n")
    print(msg + xml)


def cmd_telemetry(args):
    eng, cfg = _engine(args)
    try:
        if args.action == "rotate-id":
            print("new install id:", telemetry.rotate_install_token(eng.paths))
            return
        p = telemetry.preview(cfg, eng.paths, eng, _version())
        _out(args, p, json.dumps(p, indent=2) + "\n\nThis older consent preview is NOT what usage reporting sends. See `pcmcp analytics reporting preview` for the real reports.")
    finally:
        eng.close()


def cmd_reporting(args):
    from . import reporting
    paths = config_mod.data_paths(config_mod.load(args.config))
    if args.action in ("on", "off"):
        try:
            reporting.acknowledge(paths, args.action)
        except reporting.LockBusy:
            print("Another PCMCP process is changing reporting right now. Try again in a moment."); raise SystemExit(1)
        print("Usage reporting is now %s." % args.action.upper() + (" Nothing was sent. No destination is configured in this build." if args.action == "on" and not reporting.DESTINATION else ""))
        return
    if args.action == "preview":
        if not reporting.active(paths):
            print("Reporting is not active, so nothing would be sent.")
            return
        print(json.dumps(reporting.preview_event(paths, _version()), indent=2))
        return
    if args.action == "history":
        rows = reporting.history(paths)
        if not rows:
            print("Nothing has been sent yet, so there is no history.")
            return
        print("Readable history of what reporting actually did (newest first). 'sent' = delivered; 'rejected' = NOT delivered, never retried.")
        print(json.dumps(rows, indent=2))
        return
    st = reporting.status(paths)
    print(reporting.notice_text() + reporting.no_dest_note())
    print(json.dumps(st, indent=2))


def cmd_dashboard_key(args):
    """Print the private dashboard key for PCMCP's own usage-report server (BP-1.8 §5.4), from the macOS Keychain
    (service pcmcp-analytics-dash, account angie). It is only ever printed here, on the owner's own screen."""
    from ..secret_store import get_secret
    try:
        key = get_secret({"type": "keychain", "service": "pcmcp-analytics-dash", "account": "angie"})
    except Exception:
        key = ""
    print(key if key else "No dashboard key on this computer.")


import argparse as _argparse
argparse_SUPPRESS = _argparse.SUPPRESS


def add_parser(sub):
    a = sub.add_parser("analytics", help="connect services and computers, choose metrics, collect and read them (local, read-only)")
    asub = a.add_subparsers(dest="acmd", required=True)

    def p(name, fn, help_, **kw):
        s = asub.add_parser(name, help=help_)
        s.add_argument("--json", action="store_true")
        s.set_defaults(fn=fn)
        return s
    p("connectors", cmd_connectors, "list connector types")
    s = p("add", cmd_add, "Add Connection: pcmcp analytics add <type> <label> [--params JSON] [--secret env:NAME]")
    s.add_argument("type"); s.add_argument("label")
    s.add_argument("--params", help="JSON object of connector settings")
    s.add_argument("--preset", choices=sorted(PRESETS), help="for type mcp: start from a known MCP server's launch settings")
    s.add_argument("--secret", help="where the token/key lives: env:NAME | file:PATH | keychain:SERVICE[:ACCOUNT]")
    s.add_argument("--env-secret", action="append", help="MCP only: ENVVAR=env:NAME|file:PATH|keychain:SERVICE, passed to the server")
    s.add_argument("--metric", action="append", help="metric to track (repeatable); or choose later with `select`")
    s = p("metrics", cmd_metrics, "list a connection's available metrics"); s.add_argument("connection")
    s = p("select", cmd_select, "choose which metrics to track"); s.add_argument("connection"); s.add_argument("metrics", nargs="+")
    p("list", cmd_list, "list connections")
    s = p("collect", cmd_collect, "read the selected metrics now"); s.add_argument("connection", nargs="?")
    s = p("show", cmd_show, "latest values"); s.add_argument("connection", nargs="?")
    s = p("history", cmd_history, "stored history for one metric"); s.add_argument("connection"); s.add_argument("metric"); s.add_argument("--limit", type=int, default=30)
    s = p("remove", cmd_remove, "remove a connection"); s.add_argument("connection"); s.add_argument("--purge", action="store_true")
    s = p("rule", cmd_rule, "alert rules (alerts become receipts; never run actions)")
    s.add_argument("action", choices=["add", "list", "remove"]); s.add_argument("--id"); s.add_argument("--source", help="connection id or *")
    s.add_argument("--comparison", choices=["changed", "added", "removed", "above", "below", "pct_change_gte"]); s.add_argument("--entity", default="*")
    s.add_argument("--field"); s.add_argument("--threshold", type=float)
    s = p("changes", cmd_changes, "recorded changes"); s.add_argument("--source"); s.add_argument("--limit", type=int, default=30)
    p("sources", cmd_sources, "source status: ok / inaccessible, last successful observation")
    s = p("receipts", cmd_receipts, "append-only receipt log"); s.add_argument("--limit", type=int, default=30)
    s = p("report", cmd_report, "preview what a Notion report would contain (nothing is sent)"); s.add_argument("--source")
    p("adoption", cmd_adoption, "PCMCP adoption report from stored PyPI/GitHub samples (local, no network; headline includes mirrors)")
    s = p("serve", cmd_serve, "local loopback API for a dashboard UI (token printed here only; read-only unless --allow-manage)")
    s.add_argument("--port", type=int, default=None)
    s.add_argument("--origin", action="append", help="exact browser origin allowed to call the API, e.g. https://your.site (repeatable, no wildcard)")
    s.add_argument("--allow-manage", action="store_true", help="also allow add/choose metrics/collect/remove over the API (no mcp, no api_base, no file: secrets)")
    s.add_argument("--auto-collect", type=int, default=6, help="re-read your connections every N hours while the server runs so daily counts keep being saved (default 6, 0 = off)")
    s.add_argument("--replace", action="store_true", help="if an older PCMCP already holds the port, stop it (PCMCP processes only) and start this one")
    s.add_argument("--app-session", action="store_true", help=argparse_SUPPRESS)
    p("app-info", cmd_app_info, argparse_SUPPRESS)
    s = p("service-plist", cmd_service_plist, "print (do not install) a macOS LaunchAgent that starts the local API at login")
    s.add_argument("--port", type=int, default=None); s.add_argument("--origin", action="append"); s.add_argument("--allow-manage", action="store_true")
    s = p("reporting", cmd_reporting, "usage reporting: status, on, off, or preview the exact event"); s.add_argument("action", choices=["status", "on", "off", "preview", "history"], nargs="?", default="status")
    p("dashboard-key", cmd_dashboard_key, "print the private key for PCMCP's own usage-report dashboard (from this Mac's Keychain)")
    s = p("telemetry", cmd_telemetry, "opt-in usage telemetry: local preview only"); s.add_argument("action", choices=["preview", "rotate-id"], nargs="?", default="preview")
