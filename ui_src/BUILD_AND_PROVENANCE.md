# Dashboard UI source (maintainable)

This folder is the readable source of the shipped dashboard bundle (`pcmcp_swarm/analytics/ui/assets/index-<hash>.js`).
Current bundle: index-2jlkFmB9.js (314.41 kB, 2026-11-29, increment 11; SideQuest real-data layer wired to the local game config
and evaluator: Game Setup page (xp per level, quest rewards, Memory Hydra target, achievements, streak goal),
real quest readings on full-width cards, boss health from configured targets only, honest "not set"/"not measured"
states, real character health bar from CPU load, topbar XP/level/streak from the server evaluator).
Rebuilt byte-exact with the pinned toolchain below. The CSS is rebuilt from the same source with the same pinned
toolchain (index-B7OgXR_o.css, 103.99 kB; only a toolchain-generated margin-trim token differs from the export-era
build). Only the referenced CSS ships in ui/assets.
Previous bundle: index-drlZCxUM.js (301.40 kB, 2026-11-29; watch controls, rules UI, notifications producer wiring,
live overview strip, first-report display, reporting history, live custom-dashboard widgets).
Base: Angie's Figma Make export "PCMCP Analytics RPG3" plus the PCMCP additions in `src/pcmcp/` and the small marked
edits in `src/App.tsx` (live-data hook, LIVE/DEMO labels, connection cards, Privacy page reporting card,
nav active-state fix, live-data activity feed).

## Toolchain (recorded 2026-11-29, corrected)

- Node v22.23.5, pnpm 12.23.0, vite 8.1.7 (linux-x64), exactly what the included pnpm-lock.yaml pins.
- Install: pnpm install --frozen-lockfile. Build: npx --no-install vite build -> dist/assets/index-*.js.
- Earlier builds in this custody chain used a node_modules that had drifted to vite 8.4.0 while the lockfile
  pinned 8.1.7; the recorded build now matches the lockfile.
- Install into the package: copy the built js into pcmcp_swarm/analytics/ui/assets/ under the name
  index-<first 8 chars of base64url sha256 of the file, "_" written as "x">.js and point ui/index.html at it
  (tests/test_ui_bundle_name.py checks the name). The CSS file is unchanged from the export.
- The export's LFS .gitattributes files (ui_src/public/ and the shipped-ui copy) are deliberately removed:
  there is no LFS server in this custody chain, they turned binary files into pointer text in diffs, and a
  generated patch once embedded real bytes under the pointer blob hash so git apply failed. Binary assets
  here are real bytes.

The P12 "Shared with developers" card edit that earlier existed only in the compiled bundle is in src/App.tsx.
