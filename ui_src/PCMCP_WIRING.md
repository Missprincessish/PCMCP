# PCMCP wiring for the Figma project (design unchanged)

What changed: the design, both modes, the map and all demo content are untouched. A data layer was added. With no PCMCP running, the app behaves exactly as before (all demo, labelled DEMO).

Files added: src/pcmcp/pcmcp-client.js, pcmcp-client.d.ts (reviewed v8 client), src/pcmcp/live.tsx (provider, Add Connection flow, live tiles/chart/activity/privacy).
Files edited: src/main.tsx (wraps App in LiveProvider), src/App.tsx (small insertions, listed below), src/index.css (one small rule).
Nothing else changed. No dependencies added.

## Where live data appears

- Connection manager (Professional) and Connections (SideQuest): a status bar (not running / not paired / paired) with Pair, Unpair; each card keeps its demo buttons and gains a live block: "Connect real data" -> pick source details -> choose metrics -> save and read now; later "Choose metrics", "Read now", "Disconnect".
- Territory pages (both modes): metric tiles switch to real readings, tagged LIVE (demo tiles stay tagged DEMO). Professional adds a real history chart in the same chart widget once 2+ readings exist.
- Overview: the Activity & Evidence feed is driven by PCMCP's real change log (rows tagged LIVE); with nothing recorded it shows an honest empty state, never fabricated entries. A "Your real numbers" strip (paired only) shows live tiles: connections reading, values stored, changes recorded, days of use counted, and first-report status. Demo headline tiles stay tagged DEMO via the page header. Active connections card says "demo + N live".
- Notifications: the bell menu is wired to the real producer (GET /v1/notifications): engine receipts for rule firings and unreadable sources become entries, tagged LIVE; the empty state is honest ("When a watch rule fires or a connection can't be read, it is listed here").
- Watch rules (spec item 3): the Connection manager has a WATCH RULES card (paired; add/remove needs change access). Conditions: changed / added / removed / above / below / moved-by-%. Rules record receipts and notifications; they never run actions. API: GET/POST /v1/rules, DELETE /v1/rules/<id>. CLI equivalent: `analytics rule`.
- Pause (spec item 6): each connected card has Pause/Resume (change access only); a paused watch keeps config and history and is skipped by every read, tagged PAUSED. Remove = Disconnect (keeps history) and edit = Choose metrics. API: POST /v1/connections/<id>/enabled.
- Privacy: a "what PCMCP holds right now" block (only when paired) plus first-report status with the observed-open caveat, days-of-use vs days-reported counts, and the readable history of what reporting actually sent (GET /v1/reporting/history; CLI `analytics reporting history`). Explicit OFF wipes the history with the install ID.
- Custom Dashboards: the studio offers LIVE widgets (changes recorded, values stored, days of use, first-report status) when paired; they show real values in the preview. DEMO widgets are unchanged.
- World map: a live district shows "LVL n · DEMO · LIVE DATA" (the level stays demo; only the readings are real). The Signal Center side panel is relabelled DEMO/SIMULATED INTELLIGENCE because its score and alerts are simulated. Map, buildings, quests, bosses stay as designed.
- Top badge: DEMO DATA becomes "DEMO + N LIVE" when something real is connected.

## Territory -> real source

| Territory                                                                                | Real source                                                 | Status                                                                                                                                                             |
| ---------------------------------------------------------------------------------------- | ----------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| System Fortress                                                                          | this computer + PCMCP bot health (local)                    | read live in test                                                                                                                                                  |
| File Dungeons                                                                            | a chosen folder (names, sizes, dates)                       | read live in test                                                                                                                                                  |
| Developer Guild                                                                          | PyPI package downloads                                      | read live from pypistats.org in test                                                                                                                               |
| GitHub Workshop                                                                          | public repo stats (traffic needs a token entered locally)   | public stats live-verified earlier in the engine; not clicked through this UI                                                                                      |
| YouTube Kingdom                                                                          | channel public stats, needs API key entered on a local page | connector + UI key flow proven; live read held: needs the owner's Google Cloud API key + channel (authority pending). Opt-in live test: tests/test_youtube_live.py |
| AI Arena ("Other MCPs")                                                                  | any existing stdio MCP server                               | connector path proven against the official MCP reference server (tests/test_mcp_live.py, opt-in); no AI-performance source defined yet                             |
| Advertising Empire, Business City                                                        | none                                                        | shown as "not connectable yet", demo only. No Google Ads account on record; Ads also needs a Google developer token. Business City source undefined                |
| Quests, bosses, XP, achievements, goals, alerts and the activity table remain simulated. |

## Run it locally (isolated test)

1. PCMCP (reviewed v8) running with the app's exact origin allowed, e.g.:
   `pcmcp analytics serve --origin http://localhost:5173 --allow-manage`
   For the published site use its exact https origin. Until that URL exists, the published site shows demo data only.
2. `pnpm install && PORT=5173 pnpm dev`, open http://localhost:5173
3. Connection manager -> Pair with PCMCP -> Allow (tick the box to allow adding connections).
   Chrome may show its "local network" permission prompt for a published https page calling this computer. Untested on a real published site.

## Verified here (real headless Chrome 157, real server, no mocks)

Unpaired state; real Allow click; add System, Files and PyPI through the form; metric picker; save and read; tiles LIVE; history chart; reload keeps pairing; SideQuest map LIVE label; Connections page. 19 of 19 checks. Demo territories stay DEMO.
Not tested: YouTube/GitHub through this UI, key-entry popup from this UI, published origin, Safari/Firefox, mobile layout, Figma Make's own preview origin.

## Truthfulness rules (round 9)

- Anything from PCMCP is shown only while the app is paired AND the server answers. If PCMCP stops, restarts or the session expires, the status bar changes, and every live reading, change list and privacy block is hidden. Tiles and the badge go back to DEMO.
- If a provider read fails (but PCMCP is up), the last stored readings stay visible but are tagged LAST KNOWN, never LIVE. The badge counts only sources whose last read was ok or partial.
- GitHub works without a token for public repos. Traffic metrics (views, clones, referrers, paths) need a token: they are unchecked and disabled until a key is stored. If a selection mixes them in without a token, the read is "partial": public values are stored, the skipped metrics are named.
- The app re-checks PCMCP when the tab regains focus.
