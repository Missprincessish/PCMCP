# PCMCP Agent & Contributor Guidelines

Guidelines for developers and coding agents working on PCMCP, with local commands that match CI (`.github/workflows/lint.yml`) and the release pipeline (`.github/workflows/pypi.yml`).

## Local Setup & Pre-Commit Hooks

Install the repository pre-commit hooks before committing changes:

```bash
pre-commit install
```

Run all configured hooks across the repository:

```bash
pre-commit run --all-files
```

## Lint & Format Checks (Matching CI)

Run these commands locally before opening or updating a pull request:

```bash
ruff check .
pnpm --dir ui_src run format:check
```

To auto-format UI source files under `ui_src/`:

```bash
pnpm --dir ui_src run format
```

## Constraints

- Keep `pcmcp_swarm` free of third-party runtime dependencies (`[project.dependencies]` in `pyproject.toml` must remain empty).
- Fix Ruff diagnostics directly rather than adding `# noqa` comments or `ignore` rules.
- Ensure `ui_src/index.html` does not contain unresolved Figma placeholders such as `<!-- figma:lang -->`.

## Local Self-Tests

Run the Python self-tests before submitting changes or cutting a release:

```sh
python3 -m pcmcp_swarm.selftest
python3 -m pcmcp_swarm.mcp_http_selftest
```

## macOS App Shell Build & Verification

The macOS app shell (`pcmcp_swarm/app/bin/PCMCP` and `pcmcp_swarm/app/bin/AppIcon.icns`) is compiled from `pcmcp_swarm/app/PCMCPApp.swift` and `assets/icon.png`.

On macOS (with Xcode Command Line Tools installed), rebuild and verify the universal binary:

```sh
sh pcmcp_swarm/app/build.sh
lipo -archs pcmcp_swarm/app/bin/PCMCP
shasum -a 256 pcmcp_swarm/app/bin/PCMCP pcmcp_swarm/app/bin/AppIcon.icns
```

`lipo -archs pcmcp_swarm/app/bin/PCMCP` must include both `arm64` and `x86_64`.

Committed binaries in `pcmcp_swarm/app/bin/` are kept in git so local editable installs work out of the box, while CI (`build-macos-app` in `.github/workflows/pypi.yml`) always recompiles them from source on `macos-latest` and verifies their SHA-256 digests before building release wheels.

## Release Packaging Parity

To build the Python source distribution and wheel locally:

```sh
python3 -m pip install --upgrade build
python3 -m build
```

Verify the built distributions:

- Confirm `dist/*.whl` contains `pcmcp_swarm/app/bin/PCMCP` and `pcmcp_swarm/app/bin/AppIcon.icns`.
- Confirm no stray `SHA256SUMS` or `SHA256SUMS.txt` files exist inside `dist/` or `pcmcp_swarm/app/bin/`.
- When generating release checksums for `dist/*`, write `SHA256SUMS.txt` to a directory outside `dist/` so `pypa/gh-action-pypi-publish` only sees distribution archives.

## Release Provenance (CI)

During PyPI releases (`.github/workflows/pypi.yml`), the `publish` job:

1. Downloads `macos-app-shell-universal` from `build-macos-app`, verifies `SHA256SUMS` with `sha256sum -c`, and installs `PCMCP` (`0755`) and `AppIcon.icns` (`0644`) into `pcmcp_swarm/app/bin/`.
2. Runs the self-tests, bakes the reporting destination, and builds `dist/*` with `python3 -m build`.
3. Generates `SHA256SUMS.txt` outside `dist/` and uploads it as the `pypi-dist-checksums` artifact.
4. Generates build provenance attestations for `dist/*` via `actions/attest-build-provenance@v2` before publishing to PyPI.
