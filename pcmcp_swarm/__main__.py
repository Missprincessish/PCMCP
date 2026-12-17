"""PCMCP swarm command line.  Run from the repo root:  python3 -m pcmcp_swarm <command>

Owner-only actions (approve, execute --for-real, undo, pending approve) exist ONLY here, on the local
machine. No doorbell or check-in channel can reach them.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets as py_secrets
import sys
from pathlib import Path

from . import config as config_mod, health, plans as plans_mod, registry as reg_mod, runner, scanner, signing
from .util import atomic_write_json, now_iso, read_json


def _ctx(args):
    cfg = config_mod.load(args.config)
    return cfg, config_mod.data_paths(cfg)


def cmd_init(args):
    cpath = config_mod.config_path(args.config)
    user_cfg = read_json(cpath, {}) or {}
    if args.data_dir:
        user_cfg["data_dir"] = str(Path(args.data_dir).expanduser().resolve())
    roots = set(user_cfg.get("allowed_roots", []))
    roots.update(str(Path(r).expanduser().resolve()) for r in args.allow_root or [])
    user_cfg["allowed_roots"] = sorted(roots)
    mcp_cfg = user_cfg.get("mcp")
    if not isinstance(mcp_cfg, dict):
        mcp_cfg = {}
    for gate in config_mod.MCP_GATES:
        mcp_cfg.setdefault(gate, False)
    user_cfg["mcp"] = mcp_cfg
    if args.inbox:
        user_cfg.setdefault("checkin", {}).setdefault("local_inbox", {})["inbox_dir"] = str(Path(args.inbox).expanduser())
    if args.outbox:
        user_cfg.setdefault("checkin", {}).setdefault("local_inbox", {})["outbox_dir"] = str(Path(args.outbox).expanduser())
    atomic_write_json(cpath, user_cfg)
    cfg, paths = _ctx(args)
    for k in ("plans", "journal", "health", "quarantine", "screenshots"):
        paths[k].mkdir(parents=True, exist_ok=True)
    reg = reg_mod.build(cfg["fleet"])
    old = read_json(paths["registry"])
    if old and not args.force:
        print(f"registry exists at {paths['registry']} (use --force to rebuild from config.fleet)")
        reg = reg_mod.load(paths["registry"])
    else:
        reg_mod.save(paths["registry"], reg)
    paths["registry_key"].write_text(reg_mod.render_key(reg), encoding="utf-8")
    _keygen(cfg, force=False)
    print(f"config:   {cpath}\ndata dir: {paths['root']}\nregistry: {paths['registry']}\nkey:      {paths['registry_key']}")
    print(f"allowed roots: {cfg['allowed_roots'] or 'NONE (bots will refuse everything until you add one)'}")
    if cfg["doorbell"]["trigger"].startswith("CHANGE-ME"):
        print("NOTE: set doorbell.trigger in the config file; until then no ring can ever be valid.")


def _keygen(cfg, force):
    spec = cfg["checkin"]["secret"]
    if spec.get("type") != "file":
        return
    p = Path(spec["path"]).expanduser()
    if p.exists() and not force:
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(py_secrets.token_hex(32) + "\n", encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    print(f"wrote new check-in secret to {p} (share it with the orchestrator out of band)")


def cmd_keygen(args):
    cfg, _ = _ctx(args)
    _keygen(cfg, force=args.force)


def cmd_status(args):
    cfg, paths = _ctx(args)
    st = health.status(paths, reg_mod.load(paths["registry"]), cfg)
    print(json.dumps(st, indent=2) if args.json else health.render(st))


def cmd_scan(args):
    cfg, paths = _ctx(args)
    reg = reg_mod.load(paths["registry"])
    root = os.path.realpath(args.root)
    from .util import is_within
    if not any(is_within(root, r) for r in cfg["allowed_roots"]):
        sys.exit(f"refused: {root} is not inside allowed_roots {cfg['allowed_roots']}")
    plan, classification = scanner.build_plan(root, cfg, reg, {"kind": "local_scan", "by": "owner-cli"})
    plans_mod.save(paths, plan)
    (paths["plans"] / f"{plan['plan_hash']}.txt").write_text(plans_mod.render(plan), encoding="utf-8")
    atomic_write_json(paths["plans"] / f"{plan['plan_hash']}.classification.json", classification)
    res = runner.execute(paths, cfg, reg, plan, dry_run=True, log=lambda *_: None)
    print(plans_mod.render(plan) if not args.quiet else f"plan {plan['plan_hash']}")
    print(f"\nDRY RUN (nothing changed): {res['counts']}")
    print(f"plan hash: {plan['plan_hash']}")
    print(f"approve with: python3 -m pcmcp_swarm approve {plan['plan_hash'][:12]}")


def cmd_plan(args):
    cfg, paths = _ctx(args)
    if args.action == "list":
        for p in sorted(paths["plans"].glob("*.json")):
            if p.name.endswith(".classification.json"):
                continue
            pl = read_json(p)
            print(f"{pl['plan_hash'][:12]}  approved={plans_mod.is_approved(paths, pl['plan_hash'])}  "
                  f"{pl['body']['summary'].get('total_operations')} ops  {pl['body']['root']}")
    else:
        print(plans_mod.render(plans_mod.load(paths, args.ref)))


def cmd_approve(args):
    """SAFETY: the owner approval gate. Applies only to the exact plan hash shown."""
    cfg, paths = _ctx(args)
    reg = reg_mod.load(paths["registry"])
    plan = plans_mod.load(paths, args.ref)
    problems = plans_mod.validate(plan, reg, cfg["allowed_roots"])
    if problems:
        sys.exit("refusing to approve an invalid plan: " + "; ".join(problems))
    h = plan["plan_hash"]
    print(f"plan {h}\nsummary: {json.dumps(plan['body']['summary'])}")
    if not args.yes:
        if not sys.stdin.isatty():
            sys.exit("approval needs an interactive terminal (or --yes when you are scripting it yourself)")
        typed = input(f"Type the first 8 characters of the plan hash to approve ({h[:8]}): ").strip()
        if typed != h[:8]:
            sys.exit("not approved")
    rec = plans_mod.record_approval(paths, h)
    print(f"approved {h} at {rec['approved_at']}")
    if args.execute:
        _run_real(cfg, paths, reg, plan)


def _run_real(cfg, paths, reg, plan):
    res = runner.execute(paths, cfg, reg, plan, dry_run=False)
    print(f"result: {res['counts']}  halted: {res['halted']}")
    rep = runner.report(paths, plan)
    atomic_write_json(paths["root"] / "reports" / f"{plan['plan_hash']}.json", rep)
    print(f"report: {paths['root'] / 'reports' / (plan['plan_hash'] + '.json')}")


def cmd_execute(args):
    cfg, paths = _ctx(args)
    reg = reg_mod.load(paths["registry"])
    plan = plans_mod.load(paths, args.ref)
    if not args.for_real:
        res = runner.execute(paths, cfg, reg, plan, dry_run=True)
        print(f"DRY RUN (nothing changed): {res['counts']}. Add --for-real to execute an approved plan.")
        return
    try:
        _run_real(cfg, paths, reg, plan)
    except runner.NotApproved as e:
        sys.exit(str(e))


def cmd_undo(args):
    cfg, paths = _ctx(args)
    reg = reg_mod.load(paths["registry"])
    plan = plans_mod.load(paths, args.ref)
    res = runner.undo(paths, cfg, reg, plan, op_id=args.op)
    print(f"undo receipts: {[(r.get('op_id'), r.get('status')) for r in res['receipts']]}")


def cmd_report(args):
    cfg, paths = _ctx(args)
    plan = plans_mod.load(paths, args.ref)
    rep = runner.report(paths, plan)
    out = paths["root"] / "reports" / f"{plan['plan_hash']}.json"
    atomic_write_json(out, rep)
    if args.json:
        print(json.dumps(rep, indent=2))
        return
    print(f"REPORT {rep['plan_hash']}  approved={rep['approved']}")
    for bot, b in rep["per_bot"].items():
        print(f"  {bot:<5} executed={b['executed']:<4} undone={b['undone']:<3} errors={len(b['errors'])}  {b['first']} -> {b['last']}")
    print(f"  undo events: {len(rep['undo_events'])}\nfull report (all hashes): {out}")


def cmd_ring(args):
    cfg, _ = _ctx(args)
    from .doorbell.local import spool_ring
    print(f"rang local spool: {spool_ring(cfg, args.text)}")


def cmd_listen(args):
    cfg, paths = _ctx(args)
    from .daemon import listen
    listen(paths, cfg, once=args.once)


def cmd_checkin(args):
    cfg, paths = _ctx(args)
    from .checkin.handler import check_in
    print(check_in(paths, cfg, wake_reason="manual"))


def cmd_sign(args):
    """Reference signer (for testing, and as the spec for the orchestrator's own signer)."""
    cfg, _ = _ctx(args)
    from .secret_store import get_secret
    batch = read_json(args.file)
    batch.setdefault("schema", signing.BATCH_SCHEMA)
    batch.setdefault("schema_version", 1)
    env = signing.sign(batch, get_secret(cfg["checkin"]["secret"]))
    out = Path(args.out or (cfg["checkin"]["local_inbox"]["inbox_dir"] + f"/{batch['batch_id']}.json")).expanduser()
    atomic_write_json(out, env)
    print(f"signed batch written to {out}")


def cmd_pending(args):
    cfg, paths = _ctx(args)
    from .checkin import get_channel
    from .checkin.handler import pending, take_screenshot
    items = pending(paths)
    if args.action == "list":
        for p in items:
            print(f"{p['request_id']}  {p['kind']}  {p['target']}  {p['at']}")
        if not items:
            print("no pending requests")
        return
    match = [p for p in items if p["request_id"] == args.id]
    if not match:
        sys.exit(f"no pending request {args.id}")
    receipt, att = take_screenshot(paths, cfg, reg_mod.load(paths["registry"]), match[0]["target"], args.id)
    receipt.update(schema="pcmcp.batch_receipt", schema_version=1, batch_id=args.id, kind="screenshot", at=now_iso())
    print(f"{receipt['status']}: {receipt.get('screenshot')}  -> {get_channel(cfg).post_receipts(receipt, att)}")


def cmd_registry(args):
    cfg, paths = _ctx(args)
    reg = reg_mod.load(paths["registry"])
    print(reg_mod.render_key(reg))


def cmd_config_show(args):
    cfg, paths = _ctx(args)
    gates = {gate: bool((cfg.get("mcp") or {}).get(gate, False)) for gate in config_mod.MCP_GATES}
    info = {
        "config_path": cfg["_path"],
        "initialized": paths["registry"].exists(),
        "data_dir": cfg["data_dir"],
        "allowed_roots": list(cfg.get("allowed_roots") or []),
        "mcp": gates,
    }
    if args.json:
        print(json.dumps(info, indent=2))
        return
    print(f"config:        {info['config_path']}")
    print(f"initialized:   {info['initialized']}")
    print(f"data_dir:      {info['data_dir']}")
    print(f"allowed_roots: {info['allowed_roots'] or '[] (none)'}")
    print("mcp gates:")
    for gate, enabled in gates.items():
        print(f"  {gate}: {'on' if enabled else 'off'}")


def cmd_config_add_root(args):
    cpath = config_mod.config_path(args.config)
    user_cfg = read_json(cpath, {}) or {}
    resolved = str(Path(args.path).expanduser().resolve())
    roots = set(user_cfg.get("allowed_roots") or [])
    roots.add(resolved)
    user_cfg["allowed_roots"] = sorted(roots)
    atomic_write_json(cpath, user_cfg)
    print(f"added allowed root {resolved} in {cpath}")


def cmd_config_remove_root(args):
    cpath = config_mod.config_path(args.config)
    user_cfg = read_json(cpath, {}) or {}
    raw = str(args.path)
    expanded = str(Path(args.path).expanduser())
    resolved = str(Path(args.path).expanduser().resolve())
    targets = {raw, expanded, resolved}
    existing = list(user_cfg.get("allowed_roots") or [])
    remaining = []
    removed = False
    for r in existing:
        r_resolved = str(Path(r).expanduser().resolve())
        if r in targets or r_resolved == resolved:
            removed = True
        else:
            remaining.append(r)
    user_cfg["allowed_roots"] = sorted(set(remaining))
    atomic_write_json(cpath, user_cfg)
    if removed:
        print(f"removed allowed root {resolved} from {cpath}")
    else:
        print(f"allowed root {resolved} was not present in {cpath}")


def cmd_config_set_gate(args):
    if args.name not in config_mod.MCP_GATES:
        raise ValueError(
            f"unknown gate {args.name!r}; expected one of: {', '.join(config_mod.MCP_GATES)}"
        )
    cpath = config_mod.config_path(args.config)
    user_cfg = read_json(cpath, {}) or {}
    mcp_cfg = user_cfg.get("mcp")
    if not isinstance(mcp_cfg, dict):
        mcp_cfg = {}
    mcp_cfg[args.name] = args.value == "on"
    user_cfg["mcp"] = mcp_cfg
    atomic_write_json(cpath, user_cfg)
    print(f"set mcp.{args.name} = {args.value} in {cpath}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python3 -m pcmcp_swarm", description="PCMCP deterministic bots")
    ap.add_argument("--config", help="config file (default $PCMCP_CONFIG or ~/.pcmcp/config.json)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create config, data dir, registry, key and check-in secret")
    s.add_argument("--allow-root", action="append", help="folder the bots may touch (repeatable)")
    s.add_argument("--data-dir"); s.add_argument("--inbox"); s.add_argument("--outbox")
    s.add_argument("--force", action="store_true", help="rebuild registry from config.fleet")
    s.set_defaults(fn=cmd_init)
    s = sub.add_parser("config", help="OWNER: inspect or update local config (allowed_roots and MCP safety gates)")
    csub = s.add_subparsers(dest="config_action", required=True)
    cs = csub.add_parser("show", help="show effective config path, allowed_roots, and MCP gates")
    cs.add_argument("--json", action="store_true", help="output JSON")
    cs.set_defaults(fn=cmd_config_show)
    cs = csub.add_parser("add-root", help="add a folder to allowed_roots")
    cs.add_argument("path", help="folder path to allow")
    cs.set_defaults(fn=cmd_config_add_root)
    cs = csub.add_parser("remove-root", help="remove a folder from allowed_roots")
    cs.add_argument("path", help="folder path to remove")
    cs.set_defaults(fn=cmd_config_remove_root)
    cs = csub.add_parser("set-gate", help="enable or disable an MCP safety gate")
    cs.add_argument("name", help=f"gate name ({', '.join(config_mod.MCP_GATES)})")
    cs.add_argument("value", choices=["on", "off"], help="on or off")
    cs.set_defaults(fn=cmd_config_set_gate)
    s = sub.add_parser("keygen"); s.add_argument("--force", action="store_true"); s.set_defaults(fn=cmd_keygen)
    s = sub.add_parser("status", help="health dashboard"); s.add_argument("--json", action="store_true"); s.set_defaults(fn=cmd_status)
    s = sub.add_parser("scan", help="dry-run scan a folder and propose a plan (changes nothing)")
    s.add_argument("root"); s.add_argument("--quiet", action="store_true"); s.set_defaults(fn=cmd_scan)
    s = sub.add_parser("plan"); s.add_argument("action", choices=["show", "list"]); s.add_argument("ref", nargs="?", default="latest")
    s.set_defaults(fn=cmd_plan)
    s = sub.add_parser("approve", help="OWNER: approve one exact plan hash")
    s.add_argument("ref"); s.add_argument("--yes", action="store_true"); s.add_argument("--execute", action="store_true")
    s.set_defaults(fn=cmd_approve)
    s = sub.add_parser("execute", help="dry-run a plan; --for-real runs an approved plan")
    s.add_argument("ref"); s.add_argument("--for-real", action="store_true"); s.set_defaults(fn=cmd_execute)
    s = sub.add_parser("undo", help="OWNER: reverse a plan (or one op) from its receipts")
    s.add_argument("ref"); s.add_argument("--op"); s.set_defaults(fn=cmd_undo)
    s = sub.add_parser("report"); s.add_argument("ref"); s.add_argument("--json", action="store_true"); s.set_defaults(fn=cmd_report)
    s = sub.add_parser("ring", help="ring the local doorbell"); s.add_argument("text"); s.set_defaults(fn=cmd_ring)
    s = sub.add_parser("listen", help="run the doorbell listener"); s.add_argument("--once", action="store_true"); s.set_defaults(fn=cmd_listen)
    s = sub.add_parser("checkin", help="check in once now, without a doorbell"); s.set_defaults(fn=cmd_checkin)
    s = sub.add_parser("sign", help="sign a batch JSON with the shared secret (reference signer)")
    s.add_argument("file"); s.add_argument("--out"); s.set_defaults(fn=cmd_sign)
    s = sub.add_parser("pending", help="OWNER: list/approve pending screenshot requests")
    s.add_argument("action", choices=["list", "approve"]); s.add_argument("id", nargs="?"); s.set_defaults(fn=cmd_pending)
    s = sub.add_parser("registry", help="print the registry key"); s.set_defaults(fn=cmd_registry)
    s = sub.add_parser("mcp", help="run the MCP server (stdio) for agent clients: propose-only until the owner enables config gates")
    s.add_argument("--http", action="store_true", help="serve Streamable HTTP at /mcp instead of stdio (bearer token required)")
    s.add_argument("--host", default="127.0.0.1", help="HTTP bind address (default 127.0.0.1)")
    s.add_argument("--port", type=int, default=8765, help="HTTP port (default 8765)")
    s.add_argument("--allow-host", action="append", default=[], help="extra Host header value to accept (e.g. a tunnel hostname)")
    s.add_argument("--allow-origin", action="append", default=[], help="extra Origin to accept")
    s.set_defaults(fn=lambda args: (_ for _ in ()).throw(SystemExit(_mcp_main(args))))
    from .drive import cli as drive_cli
    drive_cli.add_parser(sub)
    from .analytics import cli as analytics_cli
    analytics_cli.add_parser(sub)
    from . import app as app_mod
    app_mod.add_parser(sub)
    args = ap.parse_args(argv)
    if argv is not None:
        args._argv = ["python3", "-m", "pcmcp_swarm", *argv]
    from .drive.api import DriveError, ForbiddenOperation
    from .analytics.connectors import ConnectorError
    _rep = _reporting_start(args)
    _ok = True
    try:
        args.fn(args)
    except (FileNotFoundError, ValueError, RuntimeError, PermissionError, DriveError, ForbiddenOperation, ConnectorError) as e:
        _ok = False
        _reporting_end(_rep, _ok)
        sys.exit(f"error: {e}")
    except BaseException as e:
        _ok = (isinstance(e, SystemExit) and e.code in (0, None))
        _reporting_end(_rep, _ok)
        raise
    _reporting_end(_rep, True)


def _reporting_surface(args) -> str:
    cmd = getattr(args, "cmd", "") or ""
    if cmd == "mcp":
        return "mcp_http" if getattr(args, "http", False) else "mcp_stdio"
    if cmd == "analytics" and getattr(args, "acmd", "") == "serve":
        return "dashboard"
    return "cli"


def _reporting_start(args):
    """Usage reporting hook. Must never break or block command startup, and never writes to stdout (the MCP protocol uses it)."""
    try:
        from . import config as _c
        from .analytics import reporting
        cfg = _c.load(args.config)
        paths = _c.data_paths(cfg)
        cmd = getattr(args, "cmd", "") or "unknown"
        surface = _reporting_surface(args)
        if cmd not in ("mcp",):      # the MCP server discloses over its own protocol-safe channel instead
            reporting.show_notice_if_needed(paths)
        res = reporting.launch(paths, _pcmcp_version(), background=True, surface=surface)
        if cmd != "mcp" and res != "scheduled":      # drain any parked outbox events in the background, never blocking startup
            reporting.flush_async(paths, _pcmcp_version(), surface=surface)
        return [paths, cmd, False, surface]
    except BaseException:
        return None


def _reporting_end(rep, ok):
    try:
        if rep and not rep[2] and rep[1] != "mcp":
            rep[2] = True        # record once even if a handled error then raises SystemExit
            from .analytics import reporting
            surface = rep[3] if len(rep) > 3 else "cli"
            reporting.record(rep[0], rep[1], ok, surface=surface)
            if surface == "cli":
                reporting.flush_async(rep[0], _pcmcp_version(), surface=surface, budget=reporting.FLUSH_BUDGET)
                reporting.wait_pending(timeout=reporting.exit_wait_budget())
    except BaseException:
        pass


def _pcmcp_version():
    try:
        from importlib.metadata import version
        return version("pcmcp")
    except Exception:
        return "unknown"


def _mcp_main(args=None):
    if args is not None and getattr(args, "http", False):
        from .mcp_http import serve_http
        return serve_http(args.host, args.port, args.allow_host, args.allow_origin)
    from .mcp_server import serve
    return serve()


if __name__ == "__main__":
    main()
