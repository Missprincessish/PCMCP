"""Named read-only terminal tasks for text triggers.

SAFETY: a task is a FIXED argv from a text-tasks JSON file (explicit drive.text_tasks config path,
~/.pcmcp/text-tasks.json, or the packaged text-tasks.default.json). Nothing from a text is passed to
it; there is no shell. Every task must use a program on the platform's read-only allowlist below,
with arguments that keep it read-only; any other task is refused when the list is loaded.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from .defaults import load_default_json
from ..util import read_json

USER_TASKS_FILE = Path.home() / ".pcmcp" / "text-tasks.json"
TASKS_FILE = Path(__file__).resolve().parents[2] / "text-tasks.json"

# program -> rule for its arguments. "any" = the program has no write/delete mode at all.
# A list = the first argument must be one of these (read-only sub-commands).
READ_ONLY_DARWIN = {
    "/bin/df": "any",
    "/bin/ps": "any",
    "/usr/bin/uptime": "any",
    "/usr/bin/sw_vers": "any",
    "/usr/bin/vm_stat": "any",
    "/bin/ls": "any",
    "/usr/bin/du": "any",
    "/usr/bin/uname": "any",
    "/usr/bin/pmset": ["-g"],
    "/usr/sbin/scutil": ["--nwi", "--dns", "--proxy"],
    "/usr/sbin/diskutil": ["list", "info"],
    "/usr/bin/brctl": ["status"],
    "/usr/sbin/system_profiler": ["SPHardwareDataType", "SPStorageDataType", "SPPowerDataType"],
}

READ_ONLY_LINUX = {
    "/bin/df": "any",
    "/usr/bin/df": "any",
    "/bin/ps": "any",
    "/usr/bin/ps": "any",
    "/usr/bin/uptime": "any",
    "/bin/ls": "any",
    "/usr/bin/ls": "any",
    "/usr/bin/du": "any",
    "/bin/uname": "any",
    "/usr/bin/uname": "any",
    "/usr/bin/free": "any",
    "/usr/bin/lsblk": "any",
    "/usr/bin/lscpu": "any",
    "/usr/bin/hostnamectl": ["status"],
    "/usr/bin/timedatectl": ["status"],
    "/bin/systemctl": ["status", "is-active", "list-units"],
    "/usr/bin/systemctl": ["status", "is-active", "list-units"],
}

READ_ONLY_WINDOWS = {
    r"C:\Windows\System32\hostname.exe": "any",
    r"C:\Windows\System32\whoami.exe": "any",
    r"C:\Windows\System32\tasklist.exe": "any",
    r"C:\Windows\System32\systeminfo.exe": "any",
    r"C:\Windows\System32\driverquery.exe": "any",
    r"C:\Windows\System32\ipconfig.exe": ["/all", "/displaydns"],
}

_SHELL_CHARS = (";", "|", "&", "`", "$(", ">", "<", "\n", "\r", "\x00")
NAME_RE = re.compile(r"^[a-z0-9_]{1,40}$")


def _norm_platform(platform: str | None = None) -> str:
    plat = (platform or sys.platform).lower()
    if plat == "darwin":
        return "darwin"
    if plat in ("win32", "cygwin", "msys"):
        return "win32"
    return "linux"


def read_only_for_platform(platform: str | None = None) -> dict:
    plat = _norm_platform(platform)
    if plat == "darwin":
        return READ_ONLY_DARWIN
    if plat == "win32":
        return READ_ONLY_WINDOWS
    return READ_ONLY_LINUX


READ_ONLY = read_only_for_platform()


def _lookup_rule(program: str, allowlist: dict, plat: str):
    if plat == "win32":
        norm = program.replace("/", "\\").lower()
        for k, v in allowlist.items():
            if k.lower() == norm:
                return v
        return None
    return allowlist.get(program)


def check_task(t: dict, platform: str | None = None) -> str | None:
    argv = t.get("argv")
    if not NAME_RE.match(str(t.get("name", ""))):
        return f"bad task name {t.get('name')!r}"
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        return f"{t.get('name')}: argv must be a list of strings"
    plat = _norm_platform(platform)
    allowlist = read_only_for_platform(plat)
    rule = _lookup_rule(argv[0], allowlist, plat)
    if rule is None:
        return f"{t['name']}: program {argv[0]} is not on the read-only list"
    if rule != "any":
        if len(argv) < 2:
            return f"{t['name']}: {argv[0]} is only allowed with {rule}"
        arg1 = argv[1].lower() if plat == "win32" else argv[1]
        allowed_args = [r.lower() for r in rule] if plat == "win32" else rule
        if arg1 not in allowed_args:
            return f"{t['name']}: {argv[0]} is only allowed with {rule}"
    if any(ch in a for a in argv for ch in _SHELL_CHARS):
        return f"{t['name']}: shell characters are not allowed"
    return None


def _task_matches_platform(t: dict, plat: str) -> bool:
    plats = t.get("platforms")
    if plats is None:
        return True
    if not isinstance(plats, list):
        return False
    normed = {_norm_platform(str(p)) for p in plats}
    return plat in normed


def _read_tasks_data(path: Path | str | None = None, dcfg: dict | None = None) -> dict:
    if path is not None:
        return read_json(Path(path).expanduser()) or {}
    explicit = (dcfg or {}).get("text_tasks")
    if explicit:
        return read_json(Path(explicit).expanduser()) or {}
    user_override = Path.home() / ".pcmcp" / "text-tasks.json"
    if user_override.exists():
        return read_json(user_override) or {}
    return load_default_json("text-tasks.default.json")


def load(path: Path | str | None = None, dcfg: dict | None = None, platform: str | None = None) -> dict:
    plat = _norm_platform(platform)
    data = _read_tasks_data(path=path, dcfg=dcfg)
    out, problems = {}, []
    for t in data.get("tasks", []):
        if not isinstance(t, dict):
            problems.append("task entry must be a JSON object")
            continue
        if not _task_matches_platform(t, plat):
            continue
        err = check_task(t, platform=plat)
        if err:
            problems.append(err)
        else:
            out[t["name"]] = t
    return {"tasks": out, "problems": problems}


def run(task: dict, out_txt: Path) -> dict:
    home = str(Path.home())
    argv = [a.replace("{HOME}", home) for a in task["argv"]]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=int(task.get("timeout", 60)), stdin=subprocess.DEVNULL)
        code, out, err = r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired as e:
        code, out, err = 124, (e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or ""), "timed out"
    out_txt.parent.mkdir(parents=True, exist_ok=True)
    out_txt.write_text(f"$ {' '.join(argv)}\n(exit {code})\n\n{out}" + (f"\n--- stderr ---\n{err}" if err else ""), encoding="utf-8")
    return {"exit": code, "lines": out.count("\n"), "first_lines": "\n".join(out.splitlines()[:6]), "output_file": out_txt.name}
