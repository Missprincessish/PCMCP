# Changelog

## 1.4.1 - 2026-12-01
Dashboard now shows only your real data. Nothing invented.
- The made-up demo numbers are gone from every page. Where there is nothing real to show, the page says what to connect. All pages and features stay: Overview with Customize and Generate report, Signal Center, Custom Dashboards, and the System Health, Files, Development, AI Agents, YouTube, Google Ads, GitHub and Business Analytics pages.
- AI Agents, Google Ads and Business Analytics have no connector yet, so they show an empty page marked "No connector yet". Overall health, Time saved and Goals have no real source and show as empty. YouTube needs your own API key. GitHub traffic needs your own token.
- New "Start here" box on first open. Sidebar layout fix. Real profile menu. Privacy page shows real counts and your real connections.
- Update notice: when the dashboard opens it asks pypi.org (one request, nothing about you or your data, at most once per 6 hours) whether a newer PCMCP exists. It shows a dismissable banner with a link to the release notes. You can turn it off in Settings.
- The dashboard still needs a window at least 1180 px wide.
- Notification switches in Settings only remember your choice; nothing sends alerts yet. Custom MCP servers can't be connected from the page yet.

## 1.4.0 - 2026-11-30
Added a dashboard you run locally, and optional usage reporting.
- Dashboard interface built on Angie Wilkinson's RPG3 Figma export, connected to live data; additions marked in ui_src/ (see ui_src/BUILD_AND_PROVENANCE.md).
- Dashboard: `pcmcp analytics serve` now also serves the interface at its own address (no separate app to run). Pair with the Allow button.
- Development page leads with total downloads since the first saved day (with the day it was last saved and any missing days), then daily and returning installs, then per-day breakdowns. Installs show "Not connected" until you connect your own PostHog project. PyPI and GitHub release-file counts are separate sources and never summed.
- The server re-reads your connections about every 6 hours while it runs (`--auto-collect`, 0 = off). Daily download counts are kept past the 90-day prune.
- Usage reporting: on by default after a one-time notice (terminal stderr, or an MCP logging notification when an AI app starts the server), easy to turn off (command, dashboard toggle, `DO_NOT_TRACK`). One pseudonymous report per day of use. Off stops sending. Reports go to PostHog (US cloud).
- New `github.release_asset_downloads` metric, and an owner-side PostHog reader (your own key, your own project).
- Fixes found in testing: concurrent runs no longer create duplicate reports for one day, turning reporting off during a send is respected, a rejected day is never counted as sent, and the first-run notice lists every field.
- Needs Python 3.9 or newer (tested on 3.9 and 3.10). Browser check: Chrome and Firefox. Safari not tested.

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
