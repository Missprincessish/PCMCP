"""Linux capture using whichever common tool is installed.
Supports Wayland (grim, spectacle) and X11 (gnome-screenshot, scrot, ImageMagick `import`).
Region capture uses grim on Wayland or import/scrot on X11, never falling back to full-screen.
"""
from __future__ import annotations

import os
import shutil
import subprocess


def _is_wayland() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY")) or os.environ.get("XDG_SESSION_TYPE", "").strip().lower() == "wayland"


def capture(target: dict, out_path) -> None:
    out = str(out_path)
    wayland = _is_wayland()
    if target.get("type") == "region":
        x, y, w, h = int(target["x"]), int(target["y"]), int(target["w"]), int(target["h"])
        if w <= 0 or h <= 0:
            raise ValueError(f"region width and height must be positive, got {w}x{h}")
        geo = f"{w}x{h}{x:+d}{y:+d}"
        region_cmds = []
        if wayland:
            region_cmds.append(["grim", "-g", f"{x},{y} {w}x{h}", out])
        region_cmds.extend([
            ["import", "-window", "root", "-crop", geo, out],
            ["scrot", "-a", f"{x},{y},{w},{h}", out],
        ])
        for cmd in region_cmds:
            if shutil.which(cmd[0]):
                subprocess.run(cmd, check=True, timeout=30)
                return
        raise RuntimeError("no region-capable screenshot tool found (install grim, imagemagick, or scrot)")

    cmds = []
    if wayland:
        cmds.extend([
            ["grim", out],
            ["spectacle", "-b", "-n", "-o", out],
        ])
    cmds.extend([
        ["gnome-screenshot", "-f", out],
        ["scrot", out],
        ["import", "-window", "root", out],
    ])
    for cmd in cmds:
        if shutil.which(cmd[0]):
            subprocess.run(cmd, check=True, timeout=30)
            return
    raise RuntimeError("no screenshot tool found (install grim, spectacle, gnome-screenshot, scrot or imagemagick)")
