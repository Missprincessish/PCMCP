# PCMCP analytics: one shared state engine (core released in 1.3.0; dashboard and usage reporting added in 1.4.0)

Connect, observe, normalize, compare, record, analyze, report. One core (`pcmcp_swarm/analytics/core.py`) compares
and records everything. Connectors only return observations. Read-only. Local by default. No telemetry. Readings stay local; collecting contacts only the sources you choose, using your own keys where a provider needs one.

    python3 -m pcmcp_swarm analytics connectors
    python3 -m pcmcp_swarm analytics add pypi pcmcp --params '{"package":"pcmcp"}' --metric pypi.downloads_daily_with_mirrors
    python3 -m pcmcp_swarm analytics add files notes --params '{"folder":"~/Notes"}' --metric files.entries
    python3 -m pcmcp_swarm analytics add github repo --params '{"repo":"owner/name"}' --secret env:GITHUB_TOKEN --metric github.stars
    python3 -m pcmcp_swarm analytics rule add --id big-day --source pypi-pcmcp --comparison above --field value --threshold 1000
    python3 -m pcmcp_swarm analytics collect | show | changes | sources | receipts | history <id> <metric>
    python3 -m pcmcp_swarm analytics adoption               # PyPI/GitHub adoption summary from stored samples (headline includes mirrors)
    python3 -m pcmcp_swarm analytics telemetry preview      # local only: nothing is sent, there is no destination

## Local API for a dashboard (`pcmcp analytics serve`)
A thin HTTP layer over the same engine (no second implementation). Loopback only, bearer token printed only in your terminal, new each run, Host check, exact-match Origin allow-list (`--origin https://your.site`, no wildcard). Read endpoints: `/v1/health connectors connections connections/<id>/metrics summary history changes sources rules receipts privacy`. Changing things (add connection, choose metrics, collect, remove) is OFF unless you start with `--allow-manage`; even then no `mcp` connections, no `api_base`, no `file:` or value secrets over the API. Responses never include secrets.
Verified: 21 offline API checks (auth, Host, Origin, preflight, limits, manage gating, secret handling) plus `python3 -m pcmcp_swarm.analytics.browser_check`, which drives real headless Chrome against an allowed and a disallowed localhost origin. NOT verified: Chrome's Local Network Access prompt for a public https page (such as a published website) calling this local server, other browsers, and any independent security review of the API. Do not treat it as ready for use until that review is done.

## Click-through Add Connection for a web UI (no token paste)
`pcmcp analytics serve --origin https://your.site --allow-manage` then the UI uses `pcmcp_swarm/analytics/frontend/pcmcp-client.js` (plain ES module + `.d.ts`; it does not replace any UI):
1. `client.pair()` opens a popup on the owner's own PCMCP showing the exact site and an Allow/Deny button (optionally "also let it change connections"). Allow posts a session token to that site's window only (postMessage with exact targetOrigin). The token works only from that origin, expires in 8 hours, and is lost when the server restarts.
2. `addConnection` / `availableMetrics` / `chooseMetrics` / `collect` / `removeConnection` are the Add Connection, pick metrics and refresh steps.
3. Key-based connectors (GitHub traffic token, YouTube API key): `client.enterKey(id)` opens a local page naming the one host the key goes to. The key goes into a private file on this computer. The UI never sees it.
Implemented providers behind this: PyPI public stats and GitHub public stats (live-verified earlier), local folder watcher. YouTube, GitHub traffic and generic MCP are fixture-tested only. Google sign-in/OAuth is NOT implemented, so there is no one-click Google Ads or Google Analytics connection. The owner still has to start `serve` in a terminal (no installer or background service yet).
Checks: `python3 -m pcmcp_swarm.analytics.selftest` (offline engine checks), `frontend_check` (the JS client under Node against a live server), `browser_check` and `click_check` (real headless Chrome, including a real click on Allow and the postMessage hand-off), `adoption_check` (adoption report and the telemetry-off network proof). Not tested: a public https page calling this local server (and Chrome's Local Network Access prompt for it), Safari/Firefox.

## Adoption report (PCMCP's own PyPI and GitHub numbers)
`pcmcp analytics adoption` (add `--json` for data) summarises what the engine already stored for `pypi` and `github` connections. It makes no network call. The PyPI headline is downloads WITH mirrors, with the without-mirrors figure beside it. Totals say how many days they cover (pypistats keeps about 180 days, so a total is "since stored", not necessarily all time). GitHub shows stars, forks, open issues, watchers and the count of published releases (paged through, up to 20 pages of 100; if the count cannot be finished within those pages it is refused with a reason rather than stored short); clones and views appear only if you stored a token, and are labelled "NOT downloads". Downloads, clones and views are never added together. Download events are not unique users or installations. To track PCMCP itself:

    pcmcp analytics add pypi pcmcp --params '{"package":"pcmcp"}' --metric pypi.downloads_daily_with_mirrors --metric pypi.downloads_daily_without_mirrors
    pcmcp analytics add github pcmcp-repo --params '{"repo":"Missprincessish/PCMCP"}' --metric github.stars --metric github.forks --metric github.open_issues --metric github.releases
    pcmcp analytics collect && pcmcp analytics adoption

## Telemetry is off, and this release cannot send any
There is no telemetry sender and no destination in this build, so enabling nothing changes nothing. `adoption_check` runs the CLI at defaults with sockets guarded (any non-loopback connect or DNS lookup is recorded and blocked) and proves none happens, with a positive control showing the guard does catch a real host. The only module that opens outbound connections is the connector HTTP helper, which runs only when you collect from a connection you added.

## Connector status
- Tested against the real service (read-only): local folder watcher, PyPI public download stats, GitHub public repo stats.
- Experimental (checked against test fixtures only, not against the live service): YouTube, GitHub traffic (needs your token with push access), generic MCP connector.
- Not available: Google sign-in/OAuth.

## Scope of this release
In: shared engine, local folder watcher, PyPI and GitHub public stats, alerts to receipts, local API and JS client, adoption report, Notion row preview, telemetry preview/allowlist (off).
Optional and disabled, not needed to ship: Notion publishing (needs an owner-authorized client), telemetry sending (needs an approved endpoint). Both are described honestly as not connected.
Separate project, excluded from this release's acceptance: cross-device (Mac/Windows) state propagation and its latency benchmark. It is not analytics work and not a gap in this release.
Not implemented: Google sign-in/OAuth, installers/background service, YouTube/GitHub-traffic/MCP live verification (fixture-tested only).

## Retention (decision pending)
Only the `samples` table is pruned (default 90 days, `analytics.retention_days`), and that prune is applied only to this feature's own analytics samples. `changes`, `states` and `receipts.jsonl` are NOT pruned and grow without limit. No policy for them is chosen yet; that is an open owner decision, and nothing here deletes any other user data.

## Network behaviour
Connector HTTP calls refuse redirects, so a credential is only ever sent to the host you configured. Google Ads: launch preset only, never run; Google's current developer-token and API-policy terms were not verified for this build, check the Google pages before relying on it.

## Also in this build
- MCP tools `analytics_summary` and `analytics_changes` (read-only). Refused unless the owner sets `mcp.allow_analytics_read: true` in the config. Existing 9 tools are unchanged.
- `analytics report`: previews rows a Notion "Metrics" database would receive (numeric metrics only, stable keys). No Notion destination is connected or written; `notion_report.publish` needs a client the owner later authorizes.
- Telemetry: allowlist validator + per-metric consent (all false by default) + preview. No sender, no destination, so nothing is transmitted. Local data still lives on disk and carries its own risk; the allowlist only keeps file, account and watch details out of any future payload.
- MCP connector protocol boundary: see the docstring in `connectors/mcp_client.py` (stdio, three requests, no server-initiated requests, tested only with an in-repo fake server).

## What is verified (see the report for dates)
- Offline fixtures (`python3 -m pcmcp_swarm.analytics.selftest`): engine behavior, GitHub traffic, YouTube, MCP connector, telemetry preview. Fixtures do NOT prove a real service accepts the calls.
- Live read-only: PyPI (pypistats.org) and GitHub public repo stats.
- Not live-verified: GitHub traffic (needs your token with push access), YouTube (needs your API key), any real MCP server (Google Ads MCP is a launch preset only).
- Not built here: native file watchers, sync/write actions, Notion publishing, telemetry sending. (Cross-device propagation is a separate project, not part of this release.)

## Rules of the engine
- Inaccessible never means deleted. Only a successful, complete listing can record a removal.
- Older observations never overwrite newer state. Identical events are recorded once.
- Rules write receipts. They never run actions.
- Secrets live in env/file/keychain references, are not stored in connection files, and are redacted from receipts.
- GitHub clones/views are not downloads; GitHub does not report source-archive downloads at all.

## PCMCP's own usage reports: server and owner dashboard (BP-1.8, 1.6.0)
Reports from PCMCP copies (see README, "Usage reporting") go to a Cloudflare Worker in `analytics-worker/` with a D1
database: `POST /v1/events` (public ingest token, size cap, rate limit, strict field checks, each report stored at most once
by its uuid), `GET /v1/stats` (private, needs the dashboard key in the `X-Dash-Key` header) and `/dash` (an empty page that
asks for the key; the key stays in that browser only). The Worker stores no IP, country or headers and has logging off.
Test installs (proof IDs, copies installed from a local file or a source folder) are always left out of the counts.

- Owner connector: `cloudflare` (`pcmcp_swarm/analytics/connectors/cloudflare.py`) reads `/v1/stats?range=90&hide_ci=1`
  with the key from the Keychain (service `pcmcp-analytics-dash`, account `angie`) and stores one sample per day.
- See the key: `pcmcp analytics dashboard-key`.
- Rotate the key: make a new random key (`python3 -c "import secrets; print(secrets.token_hex(32))"`), run
  `npx wrangler secret put DASH_KEY` in `analytics-worker/` and paste it, then update the Keychain item:
  `security add-generic-password -U -s pcmcp-analytics-dash -a angie -w` (it asks for the new key). Old browser tabs will
  ask for the key again.
- Worker checks: `cd analytics-worker && npm install && npx vitest run`. Deploy: `npx wrangler deploy`.
- History import (PostHog → D1, safe to run again): `python3 analytics-worker/scripts/import_history.py <export.jsonl> <out.sql>`
  then `npx wrangler d1 execute pcmcp-analytics --remote --file <out.sql>`.
