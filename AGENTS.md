# PCMCP Agent Guidelines

## Engineering Guardrails

- `pcmcp_swarm` has **zero third-party runtime dependencies** (`pyproject.toml`: `requires-python = ">=3.9"`). Run all Python test and selftest suites directly against the Python standard library without installing extra runtime packages.
- Do not weaken, skip, or ignore failing checks. Every verification command must run in strict mode and fail on any non-zero exit code.
- Keep this file in sync with `.github/workflows/ci.yml` whenever CI test, selftest, or build steps change.

## Local Verification

Run the exact commands executed by `.github/workflows/ci.yml` before pushing changes:

### Python suites (Python 3.9 and 3.12, stdlib-only)

```bash
python3 -m unittest discover -s tests
python3 -m pcmcp_swarm.selftest
python3 -m pcmcp_swarm.mcp_http_selftest
python3 -m pcmcp_swarm.analytics.selftest
python3 -m pcmcp_swarm.analytics.adoption_check
```

### Frontend client integration check (Python 3.12 + Node.js 22)

Requires `node` on `PATH` so `frontend_check` executes all 10 Node client checks without skipping:

```bash
python3 -m pcmcp_swarm.analytics.frontend_check
```

### Dashboard UI build (`ui_src/`, Node.js 22 + pnpm 12.23.0)

```bash
cd ui_src
pnpm install --frozen-lockfile
pnpm run build
```
