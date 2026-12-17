# AGENTS.md

Instructions for contributors and coding agents working in `Missprincessish/PCMCP`.

## Guardrails

- **Zero runtime dependencies**: `pcmcp_swarm` must remain Python stdlib-only in `pyproject.toml`. Packaging tools (`build`, `twine`) belong only in local/CI build environments, never in `[project.dependencies]`.
- **No weakened tests**: Keep all suites in `tests/`, `pcmcp_swarm/selftest.py`, `pcmcp_swarm/mcp_http_selftest.py`, `pcmcp_swarm/analytics/selftest.py`, and `pcmcp_swarm/analytics/frontend_check.py` intact and fail on any non-zero exit code.
- **UI bundle provenance**: Whenever `pcmcp_swarm/analytics/ui/assets/` is updated, keep `pcmcp_swarm/analytics/ui/index.html` and `ui_src/BUILD_AND_PROVENANCE.md` in sync with the shipped JS and CSS asset names.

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

### 2. UI bundle provenance check

```bash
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

### 3. Build distributions and run `twine check --strict`

```bash
python3 -m pip install --upgrade build twine
python3 -m build
twine check --strict dist/*
```

### 4. Clean virtualenv `--no-deps` wheel smoke test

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
print(f"Wheel smoke test OK: {pkg} ({js[0].name}, {css[0].name})")
PY
)
rm -rf /tmp/pcmcp-wheel-smoke
```
