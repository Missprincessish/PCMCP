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
CANONICAL_CLIENT = ROOT / "pcmcp_swarm" / "analytics" / "frontend" / "pcmcp-client.js"
DUPLICATE_CLIENT = SRC / "src" / "pcmcp" / "pcmcp-client.js"


def verify_single_source_client():
    if not CANONICAL_CLIENT.is_file():
        raise SystemExit(f"canonical client missing: {CANONICAL_CLIENT}")
    if DUPLICATE_CLIENT.exists():
        raise SystemExit(f"duplicate client found at {DUPLICATE_CLIENT}; ui_src must import @pcmcp-client from {CANONICAL_CLIENT}")


def main():
    verify_single_source_client()
    if "--no-build" not in sys.argv:
        import os
        env = {k: v for k, v in os.environ.items() if k != "FIGMA_PUBLIC_URL"}    # shipped UI is served from /
        subprocess.run(["npx", "--no-install", "vite", "build"], cwd=SRC, check=True, env=env)
    dist = SRC / "dist"
    js = next((dist / "assets").glob("index-*.js"))
    css = next((dist / "assets").glob("index-*.css"))
    data = js.read_bytes()
    name = "index-%s.js" % base64.urlsafe_b64encode(hashlib.sha256(data).digest())[:8].decode().replace("_", "x")
    shutil.copy2(js, UI / "assets" / name)
    shutil.copy2(css, UI / "assets" / css.name)
    html, n = re.subn(r"/assets/index-[A-Za-z0-9_-]+\.js", "/assets/" + name, (dist / "index.html").read_text())
    if n != 1 or ('/assets/' + css.name) not in html:
        raise SystemExit("built index.html does not reference exactly one bundle and its CSS from /assets/ (is FIGMA_PUBLIC_URL set?)")
    (UI / "index.html").write_text(html)
    for extra in ("favicon.png", "pcmcp-official-logo.png", "robots.txt"):
        if (dist / extra).exists():
            shutil.copy2(dist / extra, UI / extra)
    # only now that the new page is in place: old bundles go to TRASH (never deleted)
    trash = ROOT / "TRASH" / ("ui-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
    old = [p for p in (UI / "assets").glob("index-*.*") if p.name not in (name, css.name)]
    if old:
        trash.mkdir(parents=True, exist_ok=True)
        for p in old:
            shutil.move(str(p), trash / p.name)
        with open(ROOT / "TRASH" / "LOG.md", "a") as f:
            f.write(f"- {dt.date.today()} {trash.name}: replaced UI bundle files {', '.join(p.name for p in old)} (superseded by {name}; scripts/install_ui.py)\n")
    print("installed", name, css.name)


if __name__ == "__main__":
    main()
