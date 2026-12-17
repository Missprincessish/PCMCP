"""Owner approval by signature. The swarm only runs a plan Angie has SIGNED with her passphrase-protected
owner key (OpenSSH `ssh-keygen -Y sign`, built into macOS). A JSON line in a log file is never trusted.

Why: Instinct (or any process running as Angie's user) can write files, so a plain approval record could be
forged. It cannot produce a signature without the key's passphrase, which only Angie knows.

Limit (stated honestly): an agent with full shell access as the same user could still swap in its own
public key or edit this code. The owner key fingerprint is printed on every approval and run, and recorded
in the run evidence, so a swapped key is visible. Closing that fully needs a separate OS account.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path, PureWindowsPath

from ..util import canonical_json, now_iso, read_json

NAMESPACE = "pcmcp-drive-approval"
IDENTITY = "pcmcp-owner"

# Fixed OS system pin paths. Never configurable via --config or environment variables.
_MACOS_PIN_PATH = Path("/Library/Application Support/PCMCP/owner_key.pin")
_LINUX_PIN_PATH = Path("/etc/pcmcp/owner_key.pin")
_WINDOWS_PIN_PATH_STR = r"C:\ProgramData\PCMCP\owner_key.pin"

_WINDOWS_ADMIN_PRINCIPALS = frozenset({
    r"NT AUTHORITY\SYSTEM",
    "SYSTEM",
    r"BUILTIN\ADMINISTRATORS",
    "ADMINISTRATORS",
    r"NT SERVICE\TRUSTEDINSTALLER",
})
_WINDOWS_INHERIT_FLAGS = frozenset({"I", "OI", "CI", "IO", "NP"})
_WINDOWS_READONLY_PERMS = frozenset({"R", "RX", "GR", "GE", "RD", "REA", "RA", "X", "RC", "S", "N"})
_ICACLS_ACE_RE = re.compile(r"^(.+?):((?:\([^()]+\))+)$")
_ICACLS_SUMMARY_RE = re.compile(
    r"(?i)^Successfully processed\s+\d+\s+files;\s+Failed processing\s+(\d+)\s+files"
)


def _default_pin_path(platform: str | None = None):
    plat = (platform or sys.platform).lower()
    if plat == "darwin":
        return _MACOS_PIN_PATH
    if plat in ("win32", "cygwin", "msys"):
        return Path(_WINDOWS_PIN_PATH_STR) if os.name == "nt" else PureWindowsPath(_WINDOWS_PIN_PATH_STR)
    return _LINUX_PIN_PATH


# TRUST ANCHOR: a privileged system file at a FIXED path (not configurable).
PIN_PATH = _default_pin_path()


def pin_location(dcfg: dict | None = None) -> tuple:
    """(path, must_be_privileged). Production always uses the fixed OS system pin; nothing in the
    environment or config can redirect it. (Only `drive/_testentry.py`, which refuses any config but
    the loopback fake Drive, replaces this function for the offline selftest.)"""
    return _default_pin_path(), True


def _verify_windows_acl(target) -> None:
    """Fail-closed Windows ACL verification via stdlib subprocess calling icacls."""
    target_str = str(target)
    try:
        r = subprocess.run(["icacls", target_str], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PermissionError(f"unable to verify Windows ACL on {target_str} via icacls: {exc}") from exc
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip()
        raise PermissionError(f"icacls failed for {target_str} (exit {r.returncode}): {detail}")

    saw_admin = False
    ace_count = 0
    for raw_line in r.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        summary = _ICACLS_SUMMARY_RE.match(line)
        if summary:
            if int(summary.group(1)) != 0:
                raise PermissionError(f"icacls reported failed processing on {target_str}")
            continue
        if line.lower().startswith(target_str.lower()):
            rest = line[len(target_str):].strip()
            if not rest:
                continue
            line = rest
        m = _ICACLS_ACE_RE.fullmatch(line)
        if not m:
            raise PermissionError(f"unrecognized icacls ACL entry on {target_str}: {line!r}")
        principal = m.group(1).strip()
        perm_groups = re.findall(r"\(([^()]+)\)", m.group(2))
        tokens = [tok.strip().upper() for grp in perm_groups for tok in grp.split(",") if tok.strip()]
        if not tokens:
            raise PermissionError(f"empty icacls permission entry on {target_str}: {line!r}")
        ace_count += 1
        if "DENY" in tokens:
            continue
        effective = [tok for tok in tokens if tok not in _WINDOWS_INHERIT_FLAGS]
        if not effective:
            raise PermissionError(f"unrecognized icacls permissions on {target_str}: {line!r}")
        if principal.upper() in _WINDOWS_ADMIN_PRINCIPALS:
            saw_admin = True
            continue
        non_readonly = [tok for tok in effective if tok not in _WINDOWS_READONLY_PERMS]
        if non_readonly:
            raise PermissionError(
                f"{target_str} grants non-admin write/privileged permissions to {principal} ({','.join(non_readonly)}); refusing to trust the pin"
            )

    if ace_count == 0 or not saw_admin:
        raise PermissionError(f"icacls could not confirm administrator-only write ACLs on {target_str}; refusing to trust the pin")


def read_pin(dcfg: dict | None = None) -> str:
    path, need_privileged = pin_location(dcfg)
    if not path.exists():
        raise FileNotFoundError(f"owner key pin missing at {path}; run the elevation command printed by `drive owner-setup`")
    if need_privileged:
        if sys.platform.lower() in ("win32", "cygwin", "msys"):
            for target in (path, path.parent):
                _verify_windows_acl(target)
        else:
            for target in (path, path.parent):
                st = target.stat()
                if st.st_uid != 0 or st.st_mode & 0o022:
                    raise PermissionError(f"{target} must be owned by root and not group/world-writable; refusing to trust the pin")
    pin = path.read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"SHA256:[A-Za-z0-9+/=]+", pin):
        raise ValueError(f"owner key pin at {path} is not a SHA256 key fingerprint")
    return pin


def no_agent_env() -> dict:
    """SAFETY: without SSH_AUTH_SOCK, a key loaded in ssh-agent cannot sign without the passphrase prompt."""
    return {k: v for k, v in os.environ.items() if k not in ("SSH_AUTH_SOCK", "SSH_AGENT_PID")}


def paths(dcfg: dict) -> tuple:
    return Path(dcfg["owner_key"]).expanduser(), Path(dcfg["owner_allowed_signers"]).expanduser()


def _ssh(args, **kw):
    return subprocess.run(["ssh-keygen", *args], capture_output=True, text=True, **kw)


def fingerprint(dcfg: dict) -> str | None:
    key, _ = paths(dcfg)
    pub = Path(str(key) + ".pub")
    if not pub.exists():
        return None
    r = _ssh(["-l", "-f", str(pub)])
    return r.stdout.split()[1] if r.returncode == 0 and len(r.stdout.split()) > 1 else None


def write_allowed_signers(dcfg: dict) -> None:
    key, allowed = paths(dcfg)
    pub = Path(str(key) + ".pub").read_text().split()
    allowed.parent.mkdir(parents=True, exist_ok=True)
    allowed.write_text(f'{IDENTITY} namespaces="{NAMESPACE}" {pub[0]} {pub[1]}\n')


def has_passphrase(dcfg: dict) -> bool:
    key, _ = paths(dcfg)
    return _ssh(["-y", "-P", "", "-f", str(key)]).returncode != 0


def pin_instructions(fp: str, platform: str | None = None) -> str:
    plat = (platform or sys.platform).lower()
    pin_path = _default_pin_path(plat)
    d = pin_path.parent
    if plat == "darwin":
        return (
            "\nNow pin this key so nothing running as your user can swap it (asks for your Mac password):\n"
            f'  sudo mkdir -p "{d}" && echo "{fp}" | sudo tee "{pin_path}" >/dev/null && sudo chown -R root:wheel "{d}" && sudo chmod 755 "{d}" && sudo chmod 644 "{pin_path}"\n'
            "Do NOT add this key to ssh-agent or the macOS keychain."
        )
    if plat in ("win32", "cygwin", "msys"):
        return (
            "\nNow pin this key from an Administrator PowerShell or Command Prompt so non-admin processes cannot swap it:\n"
            f'  mkdir "{d}"\n'
            f'  echo {fp}> "{pin_path}"\n'
            f'  icacls "{d}" /inheritance:r /grant:r "NT AUTHORITY\\SYSTEM:(OI)(CI)F" "BUILTIN\\Administrators:(OI)(CI)F" "BUILTIN\\Users:(OI)(CI)RX"\n'
            f'  icacls "{pin_path}" /inheritance:r /grant:r "NT AUTHORITY\\SYSTEM:F" "BUILTIN\\Administrators:F" "BUILTIN\\Users:R"\n'
            "Do NOT add this key to ssh-agent."
        )
    return (
        "\nNow pin this key so nothing running as your user can swap it (asks for your sudo password):\n"
        f'  sudo mkdir -p "{d}" && echo "{fp}" | sudo tee "{pin_path}" >/dev/null && sudo chown -R root:root "{d}" && sudo chmod 755 "{d}" && sudo chmod 644 "{pin_path}"\n'
        "Do NOT add this key to ssh-agent."
    )


def setup(dcfg: dict) -> str:
    """OWNER, once: create the passphrase-protected key (ssh-keygen asks the owner for the passphrase)."""
    key, _ = paths(dcfg)
    if key.exists():
        raise ValueError(f"owner key already exists at {key} (fingerprint {fingerprint(dcfg)})")
    key.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["ssh-keygen", "-t", "ed25519", "-C", IDENTITY, "-f", str(key)])
    if r.returncode != 0:
        raise RuntimeError("ssh-keygen failed; owner key not created")
    if not has_passphrase(dcfg):
        raise RuntimeError(f"the owner key at {key} has NO passphrase, so it protects nothing. Move it aside and run setup again with a passphrase.")
    write_allowed_signers(dcfg)
    fp = fingerprint(dcfg)
    print(pin_instructions(fp))
    return fp


def sign_approval(dcfg: dict, run_dir: Path, plan_hash: str, command_id: str) -> dict:
    """Write the approval payload and sign it. ssh-keygen asks for the owner passphrase."""
    key, _ = paths(dcfg)
    if not key.exists():
        raise FileNotFoundError("no owner key yet: Angie runs `python3 -m pcmcp_swarm drive owner-setup` once")
    if not has_passphrase(dcfg):
        raise RuntimeError("owner key has no passphrase; refusing to use it for approvals")
    d = run_dir / "approvals"
    d.mkdir(exist_ok=True)
    payload = {"plan_hash": plan_hash, "run": run_dir.name, "approved_at": now_iso(), "command_id": command_id,
               "key_fingerprint": fingerprint(dcfg), "namespace": NAMESPACE}
    pf = d / f"{plan_hash[:16]}-{command_id}.json"
    pf.write_bytes(canonical_json(payload))
    r = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", NAMESPACE, str(pf)], env=no_agent_env())
    sig = Path(str(pf) + ".sig")
    if r.returncode != 0 or not sig.exists():
        os.replace(pf, str(pf) + ".unsigned")
        raise RuntimeError("signing failed (wrong passphrase?); plan NOT approved")
    return dict(payload, payload_file=pf.name, signature_file=sig.name)


def verify_approval(dcfg: dict, run_dir: Path, plan_hash: str) -> dict | None:
    """Return the approval for this exact plan + run, or None. Trusted only if ssh-keygen verifies the
    signature AND the fingerprint ssh-keygen reports equals the root-owned pin. The payload's own
    key_fingerprint field is never trusted."""
    _, allowed = paths(dcfg)
    pin = read_pin(dcfg)
    if not allowed.exists():
        return None
    for pf in sorted((run_dir / "approvals").glob(f"{plan_hash[:16]}-*.json")):
        sig = Path(str(pf) + ".sig")
        if not sig.exists():
            continue
        data = pf.read_bytes()            # read ONCE: the bytes verified are the bytes parsed
        r = subprocess.run(["ssh-keygen", "-Y", "verify", "-f", str(allowed), "-I", IDENTITY, "-n", NAMESPACE, "-s", str(sig)],
                           input=data, capture_output=True)
        if r.returncode != 0:
            continue
        m = re.search(r"key (SHA256:[A-Za-z0-9+/=]+)", (r.stdout + r.stderr).decode("utf-8", "replace"))
        if not m or m.group(1) != pin:
            continue
        try:
            p = json.loads(data)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(p, dict) or canonical_json(p) != data:
            continue
        if p.get("plan_hash") == plan_hash and p.get("run") == run_dir.name and p.get("namespace") == NAMESPACE:
            return {"plan_hash": plan_hash, "run": run_dir.name, "approved_at": p.get("approved_at"),
                    "approve_command_id": p.get("command_id"), "verified_fingerprint": m.group(1),
                    "pinned_fingerprint": pin, "signature_file": sig.name}
    return None
