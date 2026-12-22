"""Typed owner CLI for ~/.pcmcp/config.json.

Standard library only. All mutations happen strictly in this local owner CLI
and are written atomically via atomic_write_json(), preserving sparse user
override files so config.load() continues to merge cleanly over config.defaults().
"""
from __future__ import annotations

import copy
import json
import math
import sys
from pathlib import Path

from . import config as config_mod
from .util import atomic_write_json

MASKED_SECRET = "***"
_TRUE_STRINGS = frozenset({"true", "1", "yes", "on"})
_FALSE_STRINGS = frozenset({"false", "0", "no", "off"})


def _mask_secrets(obj: dict, show_secrets: bool = False) -> dict:
    """Return a deep copy of a config dict with doorbell.trigger masked unless requested."""
    out = copy.deepcopy(obj)
    if show_secrets:
        return out
    doorbell = out.get("doorbell")
    if isinstance(doorbell, dict) and "trigger" in doorbell:
        trig = doorbell["trigger"]
        if isinstance(trig, str) and trig:
            doorbell["trigger"] = MASKED_SECRET
    return out


def _normalize_root(path_str: str) -> str:
    return str(Path(path_str).expanduser().resolve())


def _resolve_schema_node(defaults: dict, dot_key: str) -> tuple[list[str], object]:
    if not dot_key or dot_key.startswith(".") or dot_key.endswith(".") or ".." in dot_key:
        raise ValueError(f"invalid config key: {dot_key!r}")
    segments = dot_key.split(".")
    cur: object = defaults
    for seg in segments:
        if not isinstance(cur, dict) or seg not in cur:
            raise ValueError(f"unknown config key: {dot_key!r}")
        cur = cur[seg]
    return segments, cur


def _type_label(default_val: object) -> str:
    if isinstance(default_val, bool):
        return "bool (true|false)"
    if isinstance(default_val, int):
        return "int"
    if isinstance(default_val, float):
        return "float"
    if default_val is None:
        return "string or null"
    if isinstance(default_val, str):
        return "string"
    if isinstance(default_val, list):
        return "JSON list of strings"
    if isinstance(default_val, dict):
        return "JSON object"
    return type(default_val).__name__


def _value_matches_schema(value: object, default_val: object, dot_key: str) -> list[str]:
    """Validate a Python value against a schema default node. Returns error strings."""
    if isinstance(default_val, bool):
        if not isinstance(value, bool):
            return [f"{dot_key}: expected bool, got {type(value).__name__}"]
        return []
    if isinstance(default_val, int):
        if isinstance(value, bool) or not isinstance(value, int):
            return [f"{dot_key}: expected int, got {type(value).__name__}"]
        return []
    if isinstance(default_val, float):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            return [f"{dot_key}: expected finite number, got {type(value).__name__}"]
        return []
    if default_val is None:
        if value is not None and not isinstance(value, str):
            return [f"{dot_key}: expected string or null, got {type(value).__name__}"]
        return []
    if isinstance(default_val, str):
        if not isinstance(value, str):
            return [f"{dot_key}: expected string, got {type(value).__name__}"]
        return []
    if isinstance(default_val, list):
        if not isinstance(value, list):
            return [f"{dot_key}: expected list, got {type(value).__name__}"]
        errs = []
        for idx, item in enumerate(value):
            if not isinstance(item, str):
                errs.append(f"{dot_key}[{idx}]: expected string, got {type(item).__name__}")
        return errs
    if isinstance(default_val, dict):
        if not isinstance(value, dict):
            return [f"{dot_key}: expected object, got {type(value).__name__}"]
        errs = []
        for k, v in value.items():
            sub_key = f"{dot_key}.{k}" if dot_key else str(k)
            if k not in default_val:
                errs.append(f"unknown config key: {sub_key!r}")
            else:
                errs.extend(_value_matches_schema(v, default_val[k], sub_key))
        return errs
    return []


def _parse_typed_value(raw: str, default_val: object, dot_key: str) -> object:
    if isinstance(default_val, bool):
        low = raw.strip().lower()
        if low in _TRUE_STRINGS:
            return True
        if low in _FALSE_STRINGS:
            return False
        raise ValueError(f"invalid value for {dot_key!r}: expected {_type_label(default_val)}, got {raw!r}")
    if isinstance(default_val, int):
        s = raw.strip()
        try:
            return int(s, 10)
        except ValueError:
            raise ValueError(f"invalid value for {dot_key!r}: expected {_type_label(default_val)}, got {raw!r}") from None
    if isinstance(default_val, float):
        s = raw.strip()
        try:
            val = float(s)
        except ValueError:
            raise ValueError(f"invalid value for {dot_key!r}: expected {_type_label(default_val)}, got {raw!r}") from None
        if not math.isfinite(val):
            raise ValueError(f"invalid value for {dot_key!r}: expected finite {_type_label(default_val)}, got {raw!r}")
        return val
    if default_val is None:
        if raw.strip().lower() in ("null", "none"):
            return None
        return raw
    if isinstance(default_val, str):
        return raw
    if isinstance(default_val, list):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ValueError(
                f"invalid value for {dot_key!r}: expected {_type_label(default_val)} (e.g. '[\"a\", \"b\"]'), got {raw!r}: {e.msg}"
            ) from None
        errs = _value_matches_schema(parsed, default_val, dot_key)
        if errs:
            raise ValueError("; ".join(errs))
        return parsed
    if isinstance(default_val, dict):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ValueError(f"invalid value for {dot_key!r}: expected {_type_label(default_val)}, got {raw!r}: {e.msg}") from None
        errs = _value_matches_schema(parsed, default_val, dot_key)
        if errs:
            raise ValueError("; ".join(errs))
        return parsed
    return raw


def _check_schema(user_cfg: dict, defaults: dict, prefix: str = "") -> tuple[list[str], list[str]]:
    """Recursively validate user config against defaults. Returns (errors, warnings)."""
    errors: list[str] = []
    warnings: list[str] = []
    for k, v in user_cfg.items():
        key = f"{prefix}.{k}" if prefix else str(k)
        if k not in defaults:
            warnings.append(f"unknown config key {key!r} (ignored unless used by an extension)")
            continue
        dval = defaults[k]
        if isinstance(dval, dict):
            if not isinstance(v, dict):
                errors.append(f"{key}: expected object, got {type(v).__name__}")
            else:
                sub_err, sub_warn = _check_schema(v, dval, key)
                errors.extend(sub_err)
                warnings.extend(sub_warn)
        else:
            errors.extend(_value_matches_schema(v, dval, key))
    return errors, warnings


def _set_nested(target: dict, segments: list[str], value: object) -> None:
    cur = target
    for i, seg in enumerate(segments[:-1]):
        if seg not in cur or cur[seg] is None:
            cur[seg] = {}
        elif not isinstance(cur[seg], dict):
            bad = ".".join(segments[: i + 1])
            raise ValueError(f"cannot set nested key under non-object {bad!r}; run `python3 -m pcmcp_swarm config doctor`")
        cur = cur[seg]
    cur[segments[-1]] = value


def _get_nested(cfg: dict, segments: list[str]) -> object:
    cur: object = cfg
    for seg in segments:
        if not isinstance(cur, dict) or seg not in cur:
            raise ValueError(f"config key not found: {'.'.join(segments)!r}")
        cur = cur[seg]
    return cur


def _format_scalar(val: object) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if val is None:
        return "null"
    if isinstance(val, (dict, list)):
        return json.dumps(val, indent=2, sort_keys=True)
    return str(val)


# ------------------------------------------------------------------ commands


def cmd_show(args) -> None:
    cpath = config_mod.config_path(args.config)
    show_secrets = getattr(args, "show_secrets", False)
    if args.effective:
        eff = config_mod.load(args.config)
        eff.pop("_path", None)
        masked = _mask_secrets(eff, show_secrets=show_secrets)
        print(json.dumps(masked, indent=2, sort_keys=True))
        return

    user_cfg = config_mod.read_user_config(cpath)
    masked_user = _mask_secrets(user_cfg, show_secrets=show_secrets)
    if args.json:
        print(json.dumps(masked_user, indent=2, sort_keys=True))
        return

    eff = config_mod.load(args.config)
    print(f"config file: {cpath} ({'exists' if cpath.exists() else 'not created yet; defaults active'})")
    print("\nuser overrides:")
    print(json.dumps(masked_user, indent=2, sort_keys=True))
    print("\nmcp safety gates (effective):")
    for gate, enabled in (eff.get("mcp") or {}).items():
        print(f"  {gate:<24} {'true' if enabled else 'false'}")
    print("\nallowed_roots (effective):")
    roots = eff.get("allowed_roots") or []
    if roots:
        for r in roots:
            print(f"  {r}")
    else:
        print("  (none)")
    print("\nTip: pass --effective for the full merged config, or --show-secrets to reveal doorbell.trigger.")


def cmd_gate_list(args) -> None:
    eff = config_mod.load(args.config)
    gates = eff.get("mcp") or {}
    if getattr(args, "json", False):
        print(json.dumps(gates, indent=2, sort_keys=True))
        return
    for gate, enabled in gates.items():
        print(f"{gate:<24} {'true' if enabled else 'false'}")
    print("\nNote: MCP clients cannot change safety gates; only this local owner CLI can toggle them.")


def _cmd_gate_toggle(args, enabled: bool) -> None:
    cpath = config_mod.config_path(args.config)
    defaults = config_mod.defaults(cpath.parent)
    valid_gates = defaults.get("mcp") or {}
    gate = args.gate[4:] if args.gate.startswith("mcp.") else args.gate
    if gate not in valid_gates:
        raise ValueError(f"unknown MCP gate {args.gate!r}. Valid gates: {', '.join(valid_gates)}")
    user_cfg = config_mod.read_user_config(cpath)
    mcp_block = user_cfg.get("mcp")
    if mcp_block is None:
        mcp_block = {}
        user_cfg["mcp"] = mcp_block
    elif not isinstance(mcp_block, dict):
        raise ValueError("config key 'mcp' is not an object; run `python3 -m pcmcp_swarm config doctor`")
    mcp_block[gate] = enabled
    atomic_write_json(cpath, user_cfg)
    verb = "enabled" if enabled else "disabled"
    print(f"{verb} mcp.{gate} = {'true' if enabled else 'false'} in {cpath}")
    print("Note: MCP clients cannot change safety gates; only the local owner CLI can toggle them.")


def cmd_gate_enable(args) -> None:
    _cmd_gate_toggle(args, True)


def cmd_gate_disable(args) -> None:
    _cmd_gate_toggle(args, False)


def cmd_root_list(args) -> None:
    eff = config_mod.load(args.config)
    roots = eff.get("allowed_roots") or []
    if getattr(args, "json", False):
        print(json.dumps(roots, indent=2))
        return
    if not roots:
        print("allowed_roots: none (bots will refuse everything until you add a root)")
        return
    for r in roots:
        suffix = "" if Path(r).expanduser().exists() else "  [MISSING ON DISK]"
        print(f"{r}{suffix}")


def cmd_root_add(args) -> None:
    cpath = config_mod.config_path(args.config)
    user_cfg = config_mod.read_user_config(cpath)
    existing = user_cfg.get("allowed_roots")
    if existing is None:
        existing = []
    elif not isinstance(existing, list):
        raise ValueError("config key 'allowed_roots' is not a list; run `python3 -m pcmcp_swarm config doctor`")
    norm = _normalize_root(args.path)
    roots = {_normalize_root(r) for r in existing if isinstance(r, str)}
    already = norm in roots
    roots.add(norm)
    user_cfg["allowed_roots"] = sorted(roots)
    atomic_write_json(cpath, user_cfg)
    if not Path(norm).exists():
        print(f"WARNING: path does not currently exist on disk: {norm}")
    status = "already present in" if already else "added to"
    print(f"{status} allowed_roots: {norm}")
    print(f"allowed_roots ({len(user_cfg['allowed_roots'])}): {user_cfg['allowed_roots']}")


def cmd_root_remove(args) -> None:
    cpath = config_mod.config_path(args.config)
    user_cfg = config_mod.read_user_config(cpath)
    existing = user_cfg.get("allowed_roots")
    if existing is None:
        existing = []
    elif not isinstance(existing, list):
        raise ValueError("config key 'allowed_roots' is not a list; run `python3 -m pcmcp_swarm config doctor`")
    norm = _normalize_root(args.path)
    kept = []
    removed = False
    for r in existing:
        if isinstance(r, str) and (r == args.path or _normalize_root(r) == norm):
            removed = True
        else:
            kept.append(r)
    if not removed:
        raise ValueError(f"root not found in allowed_roots: {norm}")
    user_cfg["allowed_roots"] = sorted({_normalize_root(r) for r in kept if isinstance(r, str)})
    atomic_write_json(cpath, user_cfg)
    print(f"removed from allowed_roots: {norm}")
    print(f"remaining allowed_roots ({len(user_cfg['allowed_roots'])}): {user_cfg['allowed_roots'] or 'none'}")


def cmd_get(args) -> None:
    cpath = config_mod.config_path(args.config)
    defaults = config_mod.defaults(cpath.parent)
    segments, _ = _resolve_schema_node(defaults, args.key)
    eff = config_mod.load(args.config)
    show_secrets = getattr(args, "show_secrets", False)
    masked = _mask_secrets(eff, show_secrets=show_secrets)
    val = _get_nested(masked, segments)
    if getattr(args, "json", False):
        print(json.dumps(val, indent=2, sort_keys=True))
    else:
        print(_format_scalar(val))


def cmd_set(args) -> None:
    cpath = config_mod.config_path(args.config)
    defaults = config_mod.defaults(cpath.parent)
    segments, default_val = _resolve_schema_node(defaults, args.key)
    parsed = _parse_typed_value(args.value, default_val, args.key)
    user_cfg = config_mod.read_user_config(cpath)
    _set_nested(user_cfg, segments, parsed)
    atomic_write_json(cpath, user_cfg)
    display = MASKED_SECRET if args.key == "doorbell.trigger" and isinstance(parsed, str) and parsed else _format_scalar(parsed)
    print(f"set {args.key} = {display} in {cpath}")


def cmd_doctor(args) -> None:
    cpath = config_mod.config_path(args.config)
    defaults = config_mod.defaults(cpath.parent)
    errors: list[str] = []
    warnings: list[str] = []
    user_cfg: dict | None = None
    exists = cpath.exists()

    if not exists:
        warnings.append(f"config file does not exist yet: {cpath} (using defaults; run `python3 -m pcmcp_swarm init` to create it)")
        user_cfg = {}
    else:
        try:
            with open(cpath, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except json.JSONDecodeError as e:
            errors.append(f"invalid JSON in {cpath} (line {e.lineno}, column {e.colno}): {e.msg}")
        except (OSError, UnicodeDecodeError) as e:
            errors.append(f"cannot read config file {cpath}: {e}")
        else:
            if raw is None:
                user_cfg = {}
            elif not isinstance(raw, dict):
                errors.append(f"config file {cpath} must contain a JSON object, got {type(raw).__name__}")
            else:
                user_cfg = raw

    mcp_gates: dict = dict(defaults.get("mcp") or {})
    roots_info: list[dict] = []

    if user_cfg is not None:
        schema_errors, schema_warnings = _check_schema(user_cfg, defaults)
        errors.extend(schema_errors)
        warnings.extend(schema_warnings)

        eff = config_mod._merge(defaults, user_cfg)

        # MCP gates
        eff_mcp = eff.get("mcp")
        if isinstance(eff_mcp, dict):
            mcp_gates = {k: eff_mcp.get(k, defaults["mcp"][k]) for k in defaults["mcp"]}

        # allowed_roots
        eff_roots = eff.get("allowed_roots")
        if isinstance(eff_roots, list):
            if not eff_roots:
                warnings.append("allowed_roots is empty; bots will refuse all file operations until you add a root with `python3 -m pcmcp_swarm config root add <path>`")
            for entry in eff_roots:
                if not isinstance(entry, str):
                    continue
                p = Path(entry).expanduser()
                exists_on_disk = p.exists()
                is_dir = p.is_dir() if exists_on_disk else False
                roots_info.append({"path": entry, "exists": exists_on_disk, "is_dir": is_dir})
                if not exists_on_disk:
                    warnings.append(f"allowed_roots folder does not exist on disk: {entry}")
                elif not is_dir:
                    warnings.append(f"allowed_roots entry is not a directory: {entry}")

        # doorbell.trigger
        eff_doorbell = eff.get("doorbell")
        if isinstance(eff_doorbell, dict):
            trig = eff_doorbell.get("trigger")
            if isinstance(trig, str) and (trig.startswith("CHANGE-ME") or not trig.strip()):
                warnings.append("doorbell.trigger still uses a CHANGE-ME placeholder; set it with `python3 -m pcmcp_swarm config set doorbell.trigger <phrase>`")

    ok = len(errors) == 0
    report = {
        "ok": ok,
        "config_path": str(cpath),
        "exists": exists,
        "errors": errors,
        "warnings": warnings,
        "mcp_gates": mcp_gates,
        "allowed_roots": roots_info,
    }
    if getattr(args, "json", False):
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(f"config doctor: {cpath}")
        for err in errors:
            print(f"  ERROR: {err}")
        for warn in warnings:
            print(f"  WARN:  {warn}")
        if mcp_gates:
            gate_str = ", ".join(f"{k}={_format_scalar(v)}" for k, v in mcp_gates.items())
            print(f"  mcp gates: {gate_str}")
        if ok:
            suffix = f" ({len(warnings)} warning(s))" if warnings else ""
            print(f"RESULT: OK{suffix}")
        else:
            print(f"RESULT: FAILED ({len(errors)} error(s), {len(warnings)} warning(s))")
    if not ok:
        sys.exit(1)


# ------------------------------------------------------------------ parser


def add_parser(sub) -> None:
    cp = sub.add_parser("config", help="OWNER: inspect, validate, and safely edit ~/.pcmcp/config.json")
    csub = cp.add_subparsers(dest="config_cmd", required=True)

    s = csub.add_parser("show", help="show user overrides or merged effective config (masks doorbell.trigger)")
    s.add_argument("--effective", action="store_true", help="show full merged effective config")
    s.add_argument("--json", action="store_true", help="print JSON output")
    s.add_argument("--show-secrets", action="store_true", help="reveal doorbell.trigger instead of masking it")
    s.set_defaults(fn=cmd_show)

    gp = csub.add_parser("gate", help="list, enable, or disable MCP safety gates (mcp.allow_*)")
    gsub = gp.add_subparsers(dest="gate_cmd", required=True)
    s = gsub.add_parser("list", help="list all MCP safety gates and their current values")
    s.add_argument("--json", action="store_true", help="print JSON output")
    s.set_defaults(fn=cmd_gate_list)
    s = gsub.add_parser("enable", help="enable an MCP safety gate (owner-only)")
    s.add_argument("gate", help="gate name, e.g. allow_screenshots")
    s.set_defaults(fn=cmd_gate_enable)
    s = gsub.add_parser("disable", help="disable an MCP safety gate (owner-only)")
    s.add_argument("gate", help="gate name, e.g. allow_screenshots")
    s.set_defaults(fn=cmd_gate_disable)

    rp = csub.add_parser("root", help="list, add, or remove allowed_roots folders")
    rsub = rp.add_subparsers(dest="root_cmd", required=True)
    s = rsub.add_parser("list", help="list allowed_roots folders")
    s.add_argument("--json", action="store_true", help="print JSON output")
    s.set_defaults(fn=cmd_root_list)
    s = rsub.add_parser("add", help="resolve and add a folder to allowed_roots")
    s.add_argument("path", help="folder path to allow")
    s.set_defaults(fn=cmd_root_add)
    s = rsub.add_parser("remove", help="resolve and remove a folder from allowed_roots")
    s.add_argument("path", help="folder path to revoke")
    s.set_defaults(fn=cmd_root_remove)

    s = csub.add_parser("get", help="get one effective config value by dot-key")
    s.add_argument("key", help="dotted config key, e.g. mcp.allow_screenshots or doorbell.poll_seconds")
    s.add_argument("--json", action="store_true", help="print JSON output")
    s.add_argument("--show-secrets", action="store_true", help="reveal doorbell.trigger instead of masking it")
    s.set_defaults(fn=cmd_get)

    s = csub.add_parser("set", help="validate and set one config value by dot-key")
    s.add_argument("key", help="dotted config key, e.g. doorbell.trigger or doorbell.poll_seconds")
    s.add_argument("value", help="new value (parsed and type-checked against config defaults)")
    s.set_defaults(fn=cmd_set)

    s = csub.add_parser("doctor", help="validate config JSON syntax, schema types, allowed_roots, gates, and trigger")
    s.add_argument("--json", action="store_true", help="print JSON output")
    s.set_defaults(fn=cmd_doctor)
