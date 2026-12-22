"""Build ui_src and install the bundle into pcmcp_swarm/analytics/ui (the interface `analytics serve` ships).

JS file name = index-<first 8 chars of base64url sha256, '_' written as 'x'>.js (tests/test_ui_bundle_name.py).
Old bundles are moved to the repo's TRASH/ folder (never deleted), with a line in TRASH/LOG.md.
Usage: python3 scripts/install_ui.py [--no-build] [--check]
"""
import argparse
import base64
import datetime as dt
import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC, UI = ROOT / "ui_src", ROOT / "pcmcp_swarm" / "analytics" / "ui"
CANONICAL_CLIENT = ROOT / "pcmcp_swarm" / "analytics" / "frontend" / "pcmcp-client.js"
DUPLICATE_CLIENT = SRC / "src" / "pcmcp" / "pcmcp-client.js"
STATIC_EXTRAS = ("favicon.png", "pcmcp-official-logo.png", "robots.txt")


def verify_single_source_client(require_canonical: bool = True):
    if require_canonical and not CANONICAL_CLIENT.is_file():
        raise SystemExit(f"canonical client missing: {CANONICAL_CLIENT}")
    if DUPLICATE_CLIENT.exists():
        raise SystemExit(
            f"duplicate client found at {DUPLICATE_CLIENT}; ui_src must import @pcmcp-client from {CANONICAL_CLIENT}"
        )


def _load_expected_bundle(dist: Path):
    if not dist.is_dir():
        raise SystemExit(
            f"Built UI directory not found: {dist}. "
            "Run `python3 scripts/install_ui.py` (without --no-build) or build ui_src first."
        )
    assets_dir = dist / "assets"
    if not assets_dir.is_dir():
        raise SystemExit(f"Built UI assets directory not found: {assets_dir}")

    js_files = sorted(assets_dir.glob("index-*.js"))
    if len(js_files) != 1:
        raise SystemExit(f"Expected exactly 1 index-*.js in {assets_dir}, found {len(js_files)}")
    css_files = sorted(assets_dir.glob("index-*.css"))
    if len(css_files) != 1:
        raise SystemExit(f"Expected exactly 1 index-*.css in {assets_dir}, found {len(css_files)}")

    index_html_path = dist / "index.html"
    if not index_html_path.is_file():
        raise SystemExit(f"Built index.html not found: {index_html_path}")

    js = js_files[0]
    css = css_files[0]
    js_data = js.read_bytes()
    css_data = css.read_bytes()
    name = "index-%s.js" % base64.urlsafe_b64encode(hashlib.sha256(js_data).digest())[:8].decode().replace("_", "x")

    html, n = re.subn(
        r"/assets/index-[A-Za-z0-9_-]+\.js",
        "/assets/" + name,
        index_html_path.read_text(encoding="utf-8"),
    )
    if n != 1 or ("/assets/" + css.name) not in html:
        raise SystemExit(
            "built index.html does not reference exactly one bundle and its CSS from /assets/ (is FIGMA_PUBLIC_URL set?)"
        )

    expected = {
        f"assets/{name}": js_data,
        f"assets/{css.name}": css_data,
        "index.html": html.encode("utf-8"),
    }
    for extra in STATIC_EXTRAS:
        extra_path = dist / extra
        if extra_path.is_file():
            expected[extra] = extra_path.read_bytes()

    return name, css, html, js, expected


def _check_bundle(ui_dir: Path, name: str, css_name: str, expected: dict[str, bytes]) -> None:
    mismatches = []
    for rel_path, expected_bytes in expected.items():
        target = ui_dir / rel_path
        if not target.is_file():
            mismatches.append(f"missing: {rel_path}")
        elif target.read_bytes() != expected_bytes:
            mismatches.append(f"differs: {rel_path}")

    ui_assets = ui_dir / "assets"
    if ui_assets.is_dir():
        for p in sorted(ui_assets.glob("index-*")):
            if p.name not in (name, css_name):
                mismatches.append(f"unexpected: assets/{p.name}")

    if mismatches:
        details = "\n".join(f"  - {item}" for item in mismatches)
        raise SystemExit(
            "UI bundle drift detected between ui_src/dist and pcmcp_swarm/analytics/ui:\n"
            f"{details}\n"
            "Run `python3 scripts/install_ui.py` to rebuild and sync committed UI assets."
        )
    print("UI bundle matches ui_src:", name, css_name)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build and install or verify the dashboard UI bundle.")
    parser.add_argument("--no-build", action="store_true", help="Skip running `vite build` and use existing ui_src/dist.")
    parser.add_argument("--check", action="store_true", help="Verify committed UI bundle matches ui_src/dist without modifying files.")
    args = parser.parse_args(argv)

    verify_single_source_client(require_canonical=not args.no_build or (SRC / "src").is_dir())

    if not args.no_build:
        env = {k: v for k, v in os.environ.items() if k != "FIGMA_PUBLIC_URL"}  # shipped UI is served from /
        subprocess.run(["npx", "--no-install", "vite", "build"], cwd=SRC, check=True, env=env)

    dist = SRC / "dist"
    name, css, html, js, expected = _load_expected_bundle(dist)

    if args.check:
        _check_bundle(UI, name, css.name, expected)
        return

    (UI / "assets").mkdir(parents=True, exist_ok=True)
    shutil.copy2(js, UI / "assets" / name)
    shutil.copy2(css, UI / "assets" / css.name)
    (UI / "index.html").write_text(html, encoding="utf-8")
    for extra in STATIC_EXTRAS:
        if (dist / extra).exists():
            shutil.copy2(dist / extra, UI / extra)
    # only now that the new page is in place: old bundles go to TRASH (never deleted)
    trash = ROOT / "TRASH" / ("ui-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
    old = [p for p in (UI / "assets").glob("index-*.*") if p.name not in (name, css.name)]
    if old:
        trash.mkdir(parents=True, exist_ok=True)
        for p in old:
            shutil.move(str(p), trash / p.name)
        with open(ROOT / "TRASH" / "LOG.md", "a", encoding="utf-8") as f:
            f.write(
                f"- {dt.date.today()} {trash.name}: replaced UI bundle files {', '.join(p.name for p in old)} "
                f"(superseded by {name}; scripts/install_ui.py)\n"
            )
    print("installed", name, css.name)


if __name__ == "__main__":
    main()
