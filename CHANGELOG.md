# Changelog

## 1.3.0 - 2026-11-29
Added `pcmcp analytics`: one shared state engine with connectors, read-only and local by default.
- Connectors: local folder watcher, PyPI downloads (public) and GitHub repo stats (public), tested against the real services. Experimental, fixture-tested only: YouTube (your own key), GitHub traffic (your own token), generic MCP (stdio, read-only tools).
- Rules that write receipts and never run actions; inaccessible sources are never treated as deleted.
- Local loopback API and a plain JS client for a dashboard UI, with an Allow-button pairing flow (no token paste).
- `analytics adoption`: PyPI/GitHub adoption summary (headline includes mirrors; downloads, clones and views never combined).
- `analytics report`: preview of Notion Metrics rows (nothing sent). `analytics telemetry preview`: allowlist and consent preview (telemetry is off; there is no sender).
- GitHub: a token-only traffic metric no longer fails the public ones (partial status with a reason). New `github.releases` metric (paged, never silently truncated).
- MCP tools `analytics_summary` and `analytics_changes`, off unless `mcp.allow_analytics_read` is set.
Not included: Google OAuth, Notion publishing, telemetry sending, installers. Existing PCMCP tools and behavior are unchanged.
