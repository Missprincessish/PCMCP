"""`pcmcp app`: put a real PCMCP app in ~/Applications and open it (macOS). No Terminal needed after this one command.

The app shell is a small prebuilt universal binary (bin/PCMCP, built from PCMCPApp.swift by build.sh). Only the Mac
download of PCMCP contains it (scripts/split_wheels.py); Linux and Windows installs don't carry it. This command assembles the .app bundle on YOUR Mac (so macOS does not treat it as a download from the
internet), records which Python runs PCMCP (this one), signs it ad hoc for this computer, and opens it.
Re-running it (e.g. after an update) refreshes the app in place. `pcmcp app --remove` moves it to the Trash.
"""
from __future__ import annotations

import json
import os
import platform
import plistlib
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
APP_NAME = "PCMCP.app"
BUNDLE_ID = "io.pcmcp.app"


def _version():
    try:
        from importlib.metadata import version
        return version("pcmcp")
    except Exception:
        from .. import __version__
        return __version__


def _quit_app():
    """Quit a running PCMCP app (never launches it just to quit it)."""
    subprocess.run(["osascript", "-e", f'if application id "{BUNDLE_ID}" is running then tell application id "{BUNDLE_ID}" to quit'],
                   capture_output=True, timeout=15)


def _trash(path: Path):
    """Move to the Trash through Finder; the path goes in as an argument, never inside the script text."""
    subprocess.run(["osascript", "-e", "on run argv", "-e", 'tell application "Finder" to delete (POSIX file (item 1 of argv) as alias)',
                    "-e", "end run", str(path)], capture_output=True, timeout=30)


def app_path(dest: str | None = None) -> Path:
    return Path(dest).expanduser() / APP_NAME if dest else Path.home() / "Applications" / APP_NAME


def _read_existing_launch(app: Path) -> dict:
    try:
        data = json.loads((app / "Contents" / "Resources" / "launch.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def install(
    dest: str | None = None,
    open_it: bool = True,
    port: int | None = 8765,
    out=print,
    config: str | None = None,
    refresh_only: bool = False,
) -> Path:
    if sys.platform != "darwin":
        display_port = 8765 if port is None else port
        raise SystemExit("The PCMCP app is for macOS. On other systems run: "
                         f"{sys.executable} -m pcmcp_swarm analytics serve --allow-manage  and open http://127.0.0.1:{display_port}/")
    app = app_path(dest)
    existing = _read_existing_launch(app) if (refresh_only and app.exists()) else {}
    if port is None:
        existing_port = existing.get("port")
        port = existing_port if isinstance(existing_port, int) and 1 <= existing_port <= 65535 else 8765
    if not 1 <= port <= 65535:
        raise SystemExit("--port must be between 1 and 65535")
    binary = HERE / "bin" / "PCMCP"
    if not binary.is_file():
        mac = platform.mac_ver()[0]           # e.g. "12.6.1"; "" if macOS doesn't say
        try:
            too_old = bool(mac) and tuple(int(x) for x in mac.split(".")[:2]) < (12, 0)
        except ValueError:
            too_old = False
        if too_old:
            raise SystemExit(f"The PCMCP app needs macOS 12 or newer (this Mac runs {mac}). Everything else works: "
                             f"{shlex.join([sys.executable, '-m', 'pcmcp_swarm', 'analytics', 'serve', '--allow-manage'])}")
        raise SystemExit("This copy of PCMCP has no Mac app inside it (it was installed from the non-Mac download or from "
                         "source). Get the Mac download with: "
                         + shlex.join([sys.executable, "-m", "pip", "install", "--force-reinstall", "--no-cache-dir", "--only-binary", "pcmcp", "pcmcp"]))
    tmp = app.with_name(".PCMCP-building.app")
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "Contents" / "MacOS").mkdir(parents=True)
    (tmp / "Contents" / "Resources").mkdir(parents=True)
    shutil.copy2(binary, tmp / "Contents" / "MacOS" / "PCMCP")
    os.chmod(tmp / "Contents" / "MacOS" / "PCMCP", 0o755)
    for name in ("AppIcon.icns", "menubar.png"):
        if (HERE / "bin" / name).is_file():
            shutil.copy2(HERE / "bin" / name, tmp / "Contents" / "Resources" / name)
    cfg = config or os.environ.get("PCMCP_CONFIG") or (existing.get("config") if refresh_only else None)
    launch = {"python": sys.executable, "config": str(Path(cfg).expanduser().resolve()) if cfg else None, "port": port, "version": _version()}
    (tmp / "Contents" / "Resources" / "launch.json").write_text(json.dumps(launch, indent=2))
    info = {"CFBundleName": "PCMCP", "CFBundleDisplayName": "PCMCP", "CFBundleIdentifier": BUNDLE_ID, "CFBundleExecutable": "PCMCP",
            "CFBundlePackageType": "APPL", "CFBundleShortVersionString": _version(), "CFBundleVersion": _version(),
            "CFBundleIconFile": "AppIcon", "LSMinimumSystemVersion": "12.0", "NSHighResolutionCapable": True,
            "LSApplicationCategoryType": "public.app-category.developer-tools",
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
            "NSHumanReadableCopyright": "PCMCP. Runs only on this computer."}
    with open(tmp / "Contents" / "Info.plist", "wb") as f:
        plistlib.dump(info, f)
    sig = subprocess.run(["codesign", "--force", "--deep", "-s", "-", str(tmp)], capture_output=True, text=True)   # ad hoc, this Mac only
    if sig.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        raise SystemExit("Could not sign the app for this Mac: " + (sig.stderr or sig.stdout).strip()[-300:])
    app.parent.mkdir(parents=True, exist_ok=True)
    old = app.with_name(".PCMCP-old.app")
    if app.exists():
        if not refresh_only:
            _quit_app()
        shutil.rmtree(old, ignore_errors=True)
        app.rename(old)
        try:
            tmp.rename(app)
        except Exception:
            if old.exists() and not app.exists():
                old.rename(app)
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        shutil.rmtree(old, ignore_errors=True)       # our own previous build, replaced by the new one
    else:
        tmp.rename(app)
    subprocess.run(["/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister", "-f", str(app)], capture_output=True)
    if refresh_only:
        out(f"PCMCP app refreshed: {app}")
    else:
        out(f"PCMCP app installed: {app}")
        out("Open it any time from Launchpad, Spotlight (type PCMCP) or ~/Applications. Drag it to your Dock to keep it there.")
    if open_it and not refresh_only:
        subprocess.run(["open", str(app)])
        out("Opening it now.")
    return app


def remove(dest: str | None = None, out=print):
    app = app_path(dest)
    if not app.exists():
        out("No PCMCP app installed at " + str(app)); return
    _quit_app()
    _trash(app)
    agent = Path.home() / "Library" / "LaunchAgents" / "io.pcmcp.app.plist"
    if agent.exists():
        agent.unlink()
    out(f"Moved {app} to the Trash." if not app.exists() else f"Could not move {app} to the Trash; drag it there yourself.")


def add_parser(sub):
    s = sub.add_parser("app", help="install the PCMCP app (macOS): a Dock window + menu-bar icon, no Terminal needed after this")
    s.add_argument("--dest", help="folder to put PCMCP.app in (default ~/Applications)")
    s.add_argument("--no-open", action="store_true", help="install but don't open it")
    s.add_argument("--refresh-only", action="store_true", help="rebuild and re-sign PCMCP.app on disk without quitting or opening it")
    s.add_argument("--port", type=int, default=None)
    s.add_argument("--remove", action="store_true", help="quit the app and move it to the Trash")
    s.set_defaults(fn=lambda a: remove(a.dest) if a.remove else install(
        a.dest,
        open_it=not a.no_open and not a.refresh_only,
        port=a.port,
        config=getattr(a, "config", None),
        refresh_only=a.refresh_only,
    ))
