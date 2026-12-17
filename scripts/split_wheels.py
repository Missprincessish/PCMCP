"""Release step: turn the one built wheel into two, so only Macs download the Mac app.

usage: split_wheels.py <dist_dir>

The Mac app shell (pcmcp_swarm/app/bin/: the PCMCP program and its icon) only runs on macOS 12+. Shipping it to
Linux and Windows is dead weight, so the release publishes:
  pcmcp-X-py3-none-macosx_12_0_universal2.whl   everything, app included (pip picks this on a Mac, Intel or Apple chip)
  pcmcp-X-py3-none-any.whl                      the same package without app/bin/ (every other system)
pip always prefers the more specific Mac wheel on a Mac, so new installs and the dashboard's "Update now" both get the
right one. Standard library only; RECORD is rewritten so pip's hash checks pass.
"""
from __future__ import annotations

import base64
import hashlib
import sys
import zipfile
from pathlib import Path

MAC_ONLY = "pcmcp_swarm/app/bin/"
MAC_TAG = "py3-none-macosx_12_0_universal2"


def _hash(data: bytes) -> str:
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()


def _info(src: zipfile.ZipFile, name: str) -> zipfile.ZipInfo:
    """A fresh entry with the original's date and permissions (reusing src's ZipInfo would corrupt src)."""
    old = src.getinfo(name)
    new = zipfile.ZipInfo(name, date_time=old.date_time)
    new.external_attr = old.external_attr       # keeps bin/PCMCP executable
    new.compress_type = zipfile.ZIP_DEFLATED
    return new


def _write(src: zipfile.ZipFile, dest: Path, keep, rewrite: dict) -> None:
    """Copy src to dest, keeping names where keep(name) is true, replacing file contents from rewrite, fixing RECORD."""
    names = [n for n in src.namelist() if keep(n)]
    record = next(n for n in names if n.endswith(".dist-info/RECORD"))
    lines = []
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as out:
        for n in names:
            if n == record:
                continue
            data = rewrite.get(n, src.read(n))
            out.writestr(_info(src, n), data)
            lines.append(f"{n},{_hash(data)},{len(data)}")
        lines.append(f"{record},,")
        out.writestr(_info(src, record), "\n".join(lines) + "\n")


def split(dist: Path) -> tuple[Path, Path]:
    wheels = sorted(dist.glob("pcmcp-*-py3-none-any.whl"))
    if len(wheels) != 1:
        raise SystemExit(f"expected exactly one pcmcp-*-py3-none-any.whl in {dist}, found {[w.name for w in wheels]}")
    src_path = wheels[0]
    mac_path = src_path.with_name(src_path.name.replace("py3-none-any", MAC_TAG))
    slim_tmp = src_path.with_name(src_path.name + ".slim")
    with zipfile.ZipFile(src_path) as src:
        if not any(n.startswith(MAC_ONLY) for n in src.namelist()):
            raise SystemExit(f"{src_path.name} has no {MAC_ONLY}: build the Mac app first (pcmcp_swarm/app/build.sh)")
        wheel_meta = next(n for n in src.namelist() if n.endswith(".dist-info/WHEEL"))
        meta = src.read(wheel_meta).decode()
        if meta.count("Tag: py3-none-any") != 1:
            raise SystemExit(f"unexpected tags in {wheel_meta}: {meta!r}")
        _write(src, mac_path, lambda n: True, {wheel_meta: meta.replace("Tag: py3-none-any", "Tag: " + MAC_TAG).encode()})
        _write(src, slim_tmp, lambda n: not n.startswith(MAC_ONLY), {})
    slim_tmp.replace(src_path)
    return mac_path, src_path


if __name__ == "__main__":
    mac, slim = split(Path(sys.argv[1]))
    for p in (mac, slim):
        print(f"{p.name}  {p.stat().st_size / 1e6:.2f} MB")
