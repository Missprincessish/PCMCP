# AGENTS.md

Guidelines for developers and coding agents working on `Missprincessish/PCMCP`, with local commands that match the release pipeline in `.github/workflows/pypi.yml`.

## Guardrails

- **Zero runtime dependencies**: `pcmcp_swarm` must remain Python stdlib-only in `pyproject.toml`. Packaging tools (`build`, `twine`) belong only in local/CI build environments, never in `[project.dependencies]`.
- **No weakened tests**: Keep all suites in `tests/`, `pcmcp_swarm/selftest.py`, `pcmcp_swarm/mcp_http_selftest.py`, `pcmcp_swarm/analytics/selftest.py`, and `pcmcp_swarm/analytics/frontend_check.py` intact and fail on any non-zero exit code.
- **UI bundle provenance and drift**: Whenever `ui_src/` or `pcmcp_swarm/analytics/ui/assets/` is updated, rebuild via `python3 scripts/install_ui.py` (or verify with `python3 scripts/install_ui.py --check`) and keep `pcmcp_swarm/analytics/ui/index.html` and `ui_src/BUILD_AND_PROVENANCE.md` in sync with the shipped JS and CSS asset names.

## Local Release Verification

Run the exact checks enforced by `.github/workflows/pypi.yml` before tagging or submitting release changes.

### 1. Offline tests and selftests (requires Python 3.12+ and Node.js 22+)

```bash
export PCMCP_NO_REAL_REPORTS=1
python3 -m unittest discover -s tests -p "test_*.py"
python3 -m pcmcp_swarm.selftest
python3 -m pcmcp_swarm.mcp_http_selftest
python3 -m pcmcp_swarm.analytics.selftest
python3 -m pcmcp_swarm.analytics.frontend_check
```

### 2. UI bundle drift and provenance checks

Verify that the committed UI bundle matches `ui_src/` and `ui_src/BUILD_AND_PROVENANCE.md`:

```bash
(cd ui_src && pnpm install --frozen-lockfile)
python3 scripts/install_ui.py --check
python3 - <<'PY'
import re
from pathlib import Path

ui = Path("pcmcp_swarm/analytics/ui")
assets = sorted(p.name for p in (ui / "assets").glob("index-*.*"))
js = [a for a in assets if a.endswith(".js")]
css = [a for a in assets if a.endswith(".css")]
assert len(js) == 1 and len(css) == 1, f"Expected 1 JS and 1 CSS asset, found {assets}"

html = (ui / "index.html").read_text(encoding="utf-8")
for asset in (js[0], css[0]):
    assert f"/assets/{asset}" in html, f"{asset} not referenced in {ui / 'index.html'}"

prov = Path("ui_src/BUILD_AND_PROVENANCE.md").read_text(encoding="utf-8")
assert re.search(rf"^Current bundle:\s*{re.escape(js[0])}\b", prov, re.M), (
    f"ui_src/BUILD_AND_PROVENANCE.md Current bundle line does not name {js[0]}"
)
assert css[0] in prov, f"ui_src/BUILD_AND_PROVENANCE.md does not name {css[0]}"
print(f"UI provenance OK: {js[0]}, {css[0]}")
PY
```

### 3. macOS App Shell Build & Verification

The macOS app shell (`pcmcp_swarm/app/bin/PCMCP` and `pcmcp_swarm/app/bin/AppIcon.icns`) is compiled from `pcmcp_swarm/app/PCMCPApp.swift` and `assets/icon.png`.

On macOS (with Xcode Command Line Tools installed), rebuild and verify the universal binary:

```sh
sh pcmcp_swarm/app/build.sh
lipo -archs pcmcp_swarm/app/bin/PCMCP
shasum -a 256 pcmcp_swarm/app/bin/PCMCP pcmcp_swarm/app/bin/AppIcon.icns
```

`lipo -archs pcmcp_swarm/app/bin/PCMCP` must include both `arm64` and `x86_64`.

Committed binaries in `pcmcp_swarm/app/bin/` are kept in git so local editable installs work out of the box, while CI (`build-macos-app` in `.github/workflows/pypi.yml`) always recompiles them from source on `macos-latest` and verifies their SHA-256 digests before building release wheels.

### 4. Build distributions, `twine check --strict`, and Release Packaging Parity

```bash
python3 -m pip install --upgrade build twine
python3 -m build
twine check --strict dist/*
```

Verify the built distributions:

- Confirm `dist/*.whl` contains `pcmcp_swarm/app/bin/PCMCP` and `pcmcp_swarm/app/bin/AppIcon.icns`.
- Confirm no stray `SHA256SUMS` or `SHA256SUMS.txt` files exist inside `dist/` or `pcmcp_swarm/app/bin/`.
- When generating release checksums for `dist/*`, write `SHA256SUMS.txt` to a directory outside `dist/` so `pypa/gh-action-pypi-publish` only sees distribution archives.

### 5. Clean virtualenv `--no-deps` wheel smoke test

```bash
python3 -m venv /tmp/pcmcp-wheel-smoke
/tmp/pcmcp-wheel-smoke/bin/pip install --no-deps dist/*.whl
(
  cd /tmp
  PCMCP_NO_REAL_REPORTS=1 /tmp/pcmcp-wheel-smoke/bin/pcmcp --help >/dev/null
  PCMCP_NO_REAL_REPORTS=1 /tmp/pcmcp-wheel-smoke/bin/pcmcp-swarm --help >/dev/null
  /tmp/pcmcp-wheel-smoke/bin/python - <<'PY'
from pathlib import Path
import pcmcp_swarm

pkg = Path(pcmcp_swarm.__file__).resolve().parent
assert "pcmcp-wheel-smoke" in str(pkg), f"Imported from unexpected path: {pkg}"
ui = pkg / "analytics" / "ui"
assert (ui / "index.html").is_file(), f"Missing {ui / 'index.html'}"
assets = ui / "assets"
assert assets.is_dir(), f"Missing {assets}"
js = list(assets.glob("index-*.js"))
css = list(assets.glob("index-*.css"))
assert len(js) == 1 and len(css) == 1, f"Unexpected UI assets in wheel: {list(assets.iterdir())}"
app_bin = pkg / "app" / "bin"
assert (app_bin / "PCMCP").is_file(), f"Missing {app_bin / 'PCMCP'}"
assert (app_bin / "AppIcon.icns").is_file(), f"Missing {app_bin / 'AppIcon.icns'}"
assert not (app_bin / "SHA256SUMS").exists(), f"Unexpected SHA256SUMS in {app_bin}"
print(f"Wheel smoke test OK: {pkg} ({js[0].name}, {css[0].name})")
PY
)
rm -rf /tmp/pcmcp-wheel-smoke
```

## Release Provenance (CI)

During PyPI releases (`.github/workflows/pypi.yml`), the pipeline runs four least-privilege stages:

1. `verify` (`contents: read`): runs unit tests, core and analytics selftests, Node frontend checks, `scripts/install_ui.py --check`, and UI bundle provenance verification.
2. `build-macos-app` (`contents: read`, `macos-latest`, `needs: verify`): compiles the universal macOS app shell (`arm64` + `x86_64`), records `SHA256SUMS`, and uploads `macos-app-shell-universal`.
3. `build` (`contents: read`, `needs: [verify, build-macos-app]`): downloads `macos-app-shell-universal`, verifies `SHA256SUMS` with `sha256sum -c`, installs `PCMCP` (`0755`) and `AppIcon.icns` (`0644`) into `pcmcp_swarm/app/bin/`, builds `dist/*` with `python3 -m build`, runs `twine check --strict dist/*`, smoke-tests the wheel in a clean `--no-deps` virtualenv, generates `SHA256SUMS.txt` outside `dist/` (uploaded as `pypi-dist-checksums`), and uploads `dist/` as `pypi-dist-${{ github.run_id }}`.
4. `publish` (`contents: read`, `id-token: write`, `attestations: write`, `needs: build`): downloads `pypi-dist-${{ github.run_id }}`, generates build provenance attestations for `dist/*` via `actions/attest-build-provenance@v2`, and publishes to PyPI via trusted publishing (`pypa/gh-action-pypi-publish@release/v1`).
