# Changelog

## 1.6.0 - unreleased
Usage reports now go to PCMCP's own server instead of PostHog.
- Reports are sent to a small Cloudflare Worker with its own database, run by the PCMCP developer. It stores no IP address, country or headers and keeps no request logs. The ingest token in the code is public by design and can only add reports.
- Each daily report now also says how many times each PCMCP tool ran (tool names only), which tool or command had an error and how many times (never the error text), and whether it runs on a build robot. The first-run notice lists these (notice version 3, shown once again to people who have reporting on).
- The developer's dashboard reads the new server: `pcmcp analytics dashboard-key` prints the owner's private dashboard key from the macOS Keychain. The PostHog reader is retired; the usage history from PostHog was copied over.
- Opt-out (`DO_NOT_TRACK=1`, `PCMCP_TELEMETRY=0`, `pcmcp analytics reporting off`) is unchanged. Versions up to 1.5.2 keep sending to PostHog until they are upgraded.

## 1.5.2 - 2026-12-17
Installs from GitHub now send usage reports, the same as installs from PyPI.
- Before, the reporting address was only added to the PyPI download, so a copy installed from GitHub (`pip install git+https://github.com/Missprincessish/PCMCP`, or a GitHub source download) had no address and sent nothing. The address now lives in the code itself, so every install reports the same way.
- The address includes PostHog's write-only project key. It can only add events, never read them, and it was already inside every PyPI download.
- Running PCMCP straight out of a git checkout (its own tests, CI, a developer's copy) never sends real reports.
- Opt-out (`DO_NOT_TRACK=1`, `pcmcp analytics reporting off`) is unchanged.

Also in this release (merged since 1.5.0):
- Dashboard: visual, layout and UX fixes; works on narrower windows with collapsible side panels; dialogs and switches work from the keyboard; better text contrast (checked automatically on every change).
- MCP server: newer protocol version negotiation, checks bad requests instead of crashing on them.
- Windows fixes for archive, Drive, folder watching and screenshots.
- Bots: safer handling of same-file moves, case-only renames and folder name collisions; faster, safer log writes.

## 1.5.1 - 2026-12-17
Fix: on a fresh install, the first usage report now gets sent even on a slow connection.
- Before, the first report gave up after 3 seconds and then waited 10 minutes to try again, so it showed "queued, not sent".
- Now each send gets 5 seconds, a failed send is retried half a second later, and the next tries come after 15 s, 1 min and 5 min (10 min at most).
- The first command after a fresh install waits up to 12 seconds on exit so that first report can finish (once per install). Every other command still exits within half a second. If the connection is refused it exits right away; if the network just hangs, it waits 12 seconds at most.
- The MCP server sends its report in the background and never delays startup or the first tool call.
- Opt-out (`DO_NOT_TRACK=1`, `pcmcp analytics reporting off`) is unchanged. No other changes in this release.

## 1.5.0 - 2026-12-02
PCMCP is now an app you click to open. Your dashboard updates itself with one button.
- **PCMCP app (macOS).** Run `pcmcp app` once. It puts PCMCP in your Applications folder; after that you open it like any app (Launchpad, Spotlight, Dock). It starts PCMCP for you, opens the dashboard in its own window, and stays in the menu bar when you close the window so counting continues. Quit from the menu-bar icon. Optional "Start PCMCP when I log in". No Terminal, no commands to remember.
- **One-click update.** When a new version is on PyPI, the dashboard shows "Update now". It installs the new version into the same Python and restarts PCMCP; the window reloads on the new version.
- **Running or not, told correctly.** The dashboard works at both 127.0.0.1 and localhost, tells "not running" apart from "running but answered with an error" (and shows that error), and shows a start command that works from any Terminal (full Python path) with a Copy button.
- **Busy port.** If port 8765 is taken, PCMCP says which program holds it. If it is an older PCMCP, `--replace` stops that one (PCMCP processes only) and starts the new one.
- **Files & Storage.** Watch as many folders as you like, each its own card with a name you choose, grouped in project tabs. Paths may use ~, quotes, spaces, Terminal drag-and-drop escapes or file:// links. Every read stores file count, total size and files changed in the last 24 hours; very large folders keep those totals. When a folder can't be read, the card says why (missing, a file, no permission, macOS privacy block).
- **Status you can see at a glance.** Tracking (solid green), Not connected (amber dashed), No connector yet (grey striped), Can't read (red), Paused, Not read yet.
- **All your numbers on the Overview.** Every connected source's latest values are listed right on the Overview page, grouped by area. **Generate report** also shows the report in the page. Download (HTML or JSON) and Print are optional, never needed to see anything.
- **Install counting works.** The owner-side PostHog reader counts installs that report (first report and active days), returning installs, new installs, and installs ever, and excludes test installs (proof-script IDs and copies installed from a local file or source folder). Works with project-scoped keys (`project_id: "@current"`).
- **AI Agents page:** reads deja-vu (MIT, https://github.com/vshulcz/deja-vu) if you have it installed: sessions and messages per agent and per project, counted on your computer. PCMCP doesn't include deja-vu's code.
- **Advertising page:** Facebook & Instagram ads (Meta Ads), Instagram and TikTok accounts with your own keys, and any other ad platform (Google Ads, TikTok Ads, LinkedIn...) through a CSV export. **Business page:** Stripe sales (restricted read-only key) and any sales platform's CSV export, plus a downloads → installs → returning funnel. Also: Facebook Page, Threads, Pinterest, Mailchimp (email lists), Shopify, Gumroad and Plausible (website visitors). Only services whose official APIs let you read your own account with your own key are included; X/Twitter (paid API), LinkedIn and Google Ads (partner approval) work through CSV export. These account connectors were tested against recorded responses, not against live accounts yet.
- **Every option is real.** Animations, sounds, the humour line, Mac notifications for new alerts, and a weekly report saved to Documents/PCMCP Reports all do what they say. Fake toggles and fake notification entries are gone. Custom MCP servers: the page gives you the exact Terminal command (they start programs, so they are never added from a web page).
- Service errors now show the service's own reason (for example "Invalid OAuth access token").
- Needs Python 3.9 or newer. The app needs macOS 12 or newer.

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
