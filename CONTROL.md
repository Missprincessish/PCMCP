# CONTROL.md — PCMCP Drive Swarm Control Guide

Everything runs from a terminal via `pcmcp drive <command>` (or `python3 -m pcmcp_swarm drive <command>`).
Pass `--issued-by <name>` (for example `--issued-by agent`) on commands issued by an agent so it is recorded with each command and stamped on every receipt.
Every run-scoped command also accepts `--run <name>` (default: the latest run folder).

**Owner-only commands:** `drive owner-setup`, `drive auth`, `drive approve`, `drive rollback`, `drive trigger-setup`.
`drive run` verifies the owner's **signature** on the approval (`<run>/approvals/*.json.sig`) with `ssh-keygen -Y verify`, and accepts it only if the signing key's fingerprint equals the root-owned pin at `/Library/Application Support/PCMCP/owner_key.pin`. It never trusts `approvals.jsonl` or `--config` for approval verification. The verified fingerprint is printed at run start and saved in `summary.json`.

## 1. Commands, in run order

| Step | Command | Changes Drive? |
|---|---|---|
| Initialize defaults (`~/.pcmcp/folder-map.json`, `~/.pcmcp/text-tasks.json`) | `pcmcp drive init` (add `--force` to overwrite existing files) | no |
| Inventory export (starts a new run folder) | `pcmcp drive inventory --root root --issued-by agent` (test folder: `--root <folderId>`) | no |
| Empty plan template | `pcmcp drive plan template --issued-by agent > plan.json` | no |
| Validate a plan | `pcmcp drive plan validate --plan plan.json --issued-by agent` | no |
| Show a plan | `pcmcp drive plan show --plan plan.json --issued-by agent` | no |
| Dry run | `pcmcp drive dryrun --plan plan.json --issued-by agent` | no |
| Owner approves: signs with the owner-key passphrase (interactive TTY required) | `pcmcp drive approve <first 8 of plan hash> --plan plan.json` | no |
| Run | `pcmcp drive run --plan plan.json --issued-by agent` | **yes** |
| Pause / resume / stop | `pcmcp drive pause` · `pcmcp drive resume` · `pcmcp drive stop` | no |
| Rollback (owner) | `pcmcp drive rollback` | **yes** (restores pre-run state) |

- **Inventory lead I** commands a pool of sub-bots (`I1…I30`, config `drive.pools.I`). Each takes a folder, lists it, and hands subfolders back to the pool under a shared read throttle (`drive.reads_per_minute`). Progress is live in `<run>/status.json` (`drive status`, or the `status` text trigger). If any folder cannot be listed after retries, or `drive stop` interrupts it, the inventory is marked `complete: false` and plans built on it are refused.
- The inventory is written to `<run>/inventory.json`. It holds metadata only (id, name, type, size, folder path, dates, md5). No file contents are ever opened or downloaded.
- The plan format is documented in `DRIVE_PLAN_SPEC.md`. A plan that fails validation refuses to run. `run` also refuses without the owner's signed approval for that exact plan hash, and without a passing dry run for that exact plan.
- **Pause / stop are safe.** Sub-bots check `<run>/control.json` between chunks. Stop lets in-flight chunks finish, then exits. Re-running the same `drive run` command resumes where it left off (finished items are skipped via receipts; half-sent moves are safely retried; half-sent copies are flagged `uncertain` for manual review).
- Exit codes: `0` = OK, `2` = refused (invalid plan / dry-run blockers), `3` = finished with errors or not byte-identical.

### Create folders only
1. `pcmcp drive plan folders --name PCMCP_TEST` writes a folders-only plan into the latest run folder (requires an inventory run first and a folder map from `pcmcp drive init`). It creates the declared folders and moves nothing.
2. `pcmcp drive dryrun --plan <file>`, then owner: `pcmcp drive approve <hash-prefix> --plan <file>`.
3. `pcmcp drive run --plan <file>` (or text `PCMCP-<code> run <hash-prefix>`).
Rollback parks newly created folders in the holding folder without deleting anything.

### Never-move and skip rules
- Configure custom `never_move_rules` in `~/.pcmcp/folder-map.json` to lock folders (`locked_folder`) or prevent items from entering forbidden destinations (`forbidden_destination_prefix`).
- Rules with `"on_violation": "skip"` skip matching moves instead of failing validation and write the skipped list to `<run>/skipped-by-rule-<hash>.txt`.

## 2. Live status

- `pcmcp drive status --watch` shows the live counter: bots active, moves per minute (last 60 s), done / planned, errors, retries (rate-limit and transient, counted separately), and per-lead chunks.
- `pcmcp drive status --json` prints the same data as JSON from `<run>/status.json`.
- `<run>/chunks.json` records every chunk: lead, status (`pending`/`running`/`done`/`failed`), attempts, and which sub-bots ran it.

## 3. Receipts, logs, and proof

Run folder: `~/.pcmcp/data/drive_runs/<YYYYMMDD-HHMMSS>/`.

| File | What it is |
|---|---|
| `commands.jsonl` | Every command against this run: `command_id`, `mode`, `issued_by`, argv, time, parent process chain |
| `inventory.json`, `before_listing.json` | Metadata export and before-state snapshot |
| `plan.json`, `plan-<hash>.json`, `approvals.jsonl`, `validation-*.json`, `dryrun.json` | The plan that ran and its validation/dry-run gates |
| `receipts.jsonl` | One hash-chained line per item (`prev_hash` + `receipt_hash`) tracing each op to `command_id` |
| `status.json`, `chunks.json`, `events.jsonl` | Live state and event log |
| `after_listing.json`, `summary.json` | After-state, before-vs-after comparison, speed, sub-bots used |
| `rollback_receipts.jsonl`, `rollback_listing.json`, `rollback_summary.json` | Rollback receipts and byte-identical verification |
| `screenshots/` | Optional interval screenshots (`drive.screenshot_interval_seconds`) |

- `pcmcp drive receipts` verifies the hash chain and summarizes operations per command.
- `pcmcp drive receipts --file <fileId>` (or `--op <opId>`) prints one item's receipt alongside the exact command record that caused it.
- `pcmcp drive receipts --json` dumps all receipts as JSON.
- **Rollback** reads `receipts.jsonl` and puts every file back. Nothing is deleted: copies and created folders are parked in `_PCMCP_Rollback_Holding_<run>` outside the target folder, then the target is re-listed and compared against `before_listing.json` (`byte_identical: true`).

## 4. Text commands (macOS iMessage trigger)

An allowed sender can text a secret code plus a command to a Mac running `pcmcp drive trigger-watch`. The Mac executes the command and replies with a short summary and optional `.txt` / `.png` attachments.

**Code format** (one command per line; `<code>` is printed once by `drive trigger-setup`):

| Text | What the Mac does | What comes back |
|---|---|---|
| `PCMCP-<code> status` | Reads live status of the latest run and any active text jobs | Summary: state, done/planned, bots active, rate, errors, retries |
| `PCMCP-<code> live` | Listener health: uptime, poll rate, active jobs, last acted command, free disk | Health summary |
| `PCMCP-<code> screensaver` | Starts the Mac screensaver (bounded launch) | Launch confirmation |
| `PCMCP-<code> screenshot` | Captures the screen | `screenshot.png` |
| `PCMCP-<code> inventory drive` | Read-only Google Drive inventory (new run folder) | Summary + `drive_inventory.txt` |
| `PCMCP-<code> inventory icloud` | Look-only iCloud Drive listing | Summary + `icloud_inventory.txt` |
| `PCMCP-<code> inventory missing` | Compares iCloud Drive with local Documents and Downloads (read-only) | Summary + `icloud_local_comparison.tsv` |
| `PCMCP-<code> task <name>` | Runs one named read-only task from `~/.pcmcp/text-tasks.json` (or built-in defaults) | Exit code, first lines, and `task-<name>.txt` |
| `PCMCP-<code> browse <alias.index>` | Browses configured read-only roots (`browse help` lists available aliases) | Numbered directory listing |
| `PCMCP-<code> run <first 8+ of plan hash>` | Starts a plan the owner already signed with their passphrase | Start notice, then result summary or refusal reason |

**Built-in read-only tasks** (fixed commands, no shell, validated against `READ_ONLY` in `pcmcp_swarm/drive/tasks.py`): `disk_space`, `top_processes`, `uptime`, `macos_version`, `battery`, `memory`, `network`, `disks`, `downloads_listing`, `desktop_listing`, `icloud_size`, `icloud_sync_status`.

**Safety rules**
- **The secret is a doorbell, not an approval.** Nothing a text can reach writes, moves, or deletes except `run`, which only executes a plan carrying a valid owner passphrase signature verified against the root-owned pin (one-shot per approval, never after `drive stop` or rollback). There is no text command for `approve`, `rollback`, `pause`, or `stop`.
- **iCloud is look-only:** metadata only, never opens or downloads files, never follows symlinks.
- **`allowed_senders` is required:** the watcher fails closed if empty, and replies never go to unlisted senders.
- Only incoming texts from `allowed_senders`, within `max_age_seconds` (default 15 min) and the rate limit (default 6 per 10 min), arriving after the watcher started are acted on. Replies never contain the secret code.

**Start the watcher:** `pcmcp drive trigger-watch`

**macOS Permissions (once, for the terminal/app running the watcher):**
1. **Full Disk Access** to read `~/Library/Messages/chat.db` and list iCloud Drive.
2. **Automation → Messages** to send replies and attachments.
3. **Screen Recording** for `screenshot`.

**Settings** (`~/.pcmcp/config.json` → `"drive": {"trigger": {...}}`):
- `brain_name` (label for evidence logs; default `"agent"`).
- `allowed_senders` (list of trusted phone numbers or Apple IDs, e.g. `["+15551234567"]`).
- `browse_roots` (map of alias → directory path; defaults to `downloads`, `documents`, `icloud`).
- `reply` (`"messages"`, `"file"`, or `"none"`), `icloud_root`, `attach_staging_dir`, `poll_seconds`, `max_age_seconds`.

## One-time setup

1. Run `pcmcp drive init` to scaffold `~/.pcmcp/folder-map.json` and `~/.pcmcp/text-tasks.json` from the bundled defaults, then customize them if needed.
2. Google Cloud Console → create/select a project → enable **Google Drive API** → configure OAuth consent screen → Credentials → **OAuth client ID (Desktop app)** → download JSON.
3. Save the downloaded OAuth client JSON as `~/.pcmcp/drive_oauth_client.json`.
4. Run `pcmcp drive owner-setup` to create your passphrase-protected approval key, then run the `sudo` command it prints to pin the key fingerprint in a root-owned file. Do not add this key to `ssh-agent` or the keychain.
5. Run `pcmcp drive auth` and sign in once in your browser (full Drive scope is required to move existing files).
6. For text triggers: run `pcmcp drive trigger-setup` (prints the secret once), add `drive.trigger.allowed_senders` to `~/.pcmcp/config.json`, grant the macOS permissions above, and run `pcmcp drive trigger-watch`.
7. Optional: `pcmcp drive pools` shows the leads and sub-bot pools. Adjust them in `~/.pcmcp/config.json` under `"drive": {"pools": {"A": 10, "B": 30, "E": 10, "I": 30}}` (leads + sub-bots ≤ 100).

**Offline rehearsal:** `pcmcp drive fake-server --rate-limit-every 37`, then point `drive.api_base` at the printed loopback URL with `"auth": "none"`. Run the full offline acceptance suite with `python3 -m pcmcp_swarm.drive.selftest`.
