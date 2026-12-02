"""Build ui_src and install the bundle into pcmcp_swarm/analytics/ui (the interface `analytics serve` ships).

JS file name = index-<first 8 chars of base64url sha256, '_' written as 'x'>.js (tests/test_ui_bundle_name.py).
Old bundles are moved to the repo's TRASH/ folder (never deleted), with a line in TRASH/LOG.md.
Usage: python3 scripts/install_ui.py [--no-build]
"""
import base64
import datetime as dt
import hashlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC, UI = ROOT / "ui_src", ROOT / "pcmcp_swarm" / "analytics" / "ui"


def main():
    if "--no-build" not in sys.argv:
        subprocess.run(["npx", "--no-install", "vite", "build"], cwd=SRC, check=True)
    dist = SRC / "dist"
    js = next((dist / "assets").glob("index-*.js"))
    css = next((dist / "assets").glob("index-*.css"))
    data = js.read_bytes()
    name = "index-%s.js" % base64.urlsafe_b64encode(hashlib.sha256(data).digest())[:8].decode().replace("_", "x")
    trash = ROOT / "TRASH" / ("ui-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
    old = [p for p in (UI / "assets").glob("index-*.*") if p.name not in (name, css.name)]
    if old:
        trash.mkdir(parents=True, exist_ok=True)
        for p in old:
            shutil.move(str(p), trash / p.name)
        with open(ROOT / "TRASH" / "LOG.md", "a") as f:
            f.write(f"- {dt.date.today()} {trash.name}: replaced UI bundle files {', '.join(p.name for p in old)} (superseded by {name}; scripts/install_ui.py)\n")
    shutil.copy2(js, UI / "assets" / name)
    shutil.copy2(css, UI / "assets" / css.name)
    html = (dist / "index.html").read_text()
    html = re.sub(r"/assets/index-[A-Za-z0-9_-]+\.js", "/assets/" + name, html)
    (UI / "index.html").write_text(html)
    for extra in ("favicon.png", "pcmcp-official-logo.png", "robots.txt"):
        if (dist / extra).exists():
            shutil.copy2(dist / extra, UI / extra)
    print("installed", name, css.name)


if __name__ == "__main__":
    main()
