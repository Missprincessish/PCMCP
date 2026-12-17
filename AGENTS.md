# PCMCP Agent & Contributor Guidelines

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
