"""Usage reporting for PCMCP: ON by default after a first-run notice, with a clear OFF.

Notice gate: nothing is counted, queued or sent, and no network code runs, until the notice for this NOTICE_VERSION has been
shown on this computer. The CLI writes it once to stderr; the MCP server writes it to stderr and sends a
notifications/message logging notification right after the initialize reply (so an AI app that hides stderr may still show
it). Showing it is what turns reporting ON by default; there is no prompt and no waiting. An explicit OFF (CLI, dashboard
Privacy page) persists and clears all pending data; DO_NOT_TRACK=1 or PCMCP_TELEMETRY=0 override everything with no notice.
Sending: one event per UTC day of real use (an idle running server is never counted). The pending event is saved before the
network call, with a thread lock plus a file lock (each bounded at 10 s). A temporary failure (timeout included) is retried
once in the same run, then after BACKOFF_RETRY_STEPS seconds (15 s first, capped at BACKOFF_RETRY), always with the same event
ID (the receiver drops duplicates); a final rejection (bad token, quota, drop)
closes that day as rejected, never counts it as sent, and pauses sending for BACKOFF_FINAL seconds. DESTINATION is PCMCP's own
Cloudflare Worker, set in the source so PyPI and GitHub installs report the same way. Code running from a git checkout (tests, CI, developers'
copies) or with PCMCP_NO_REAL_REPORTS set never sends to it: live_destination() is None there, so events just stay queued.
Python 3.9+, standard library only.
"""
from __future__ import annotations

import json
import os
import platform
import re
import secrets
import sys
import threading
import time
import urllib.request
from pathlib import Path
from datetime import datetime, timezone

from ..util import atomic_write_json, now_iso, read_json, read_jsonl

NOTICE_VERSION = 3
# Where reports go. Kept in the source (not added at release time) so every copy reports the same way: a PyPI install,
# a GitHub install (pip install git+https://github.com/...), or a GitHub source download. The token is the Worker's
# ingest token: it can only add reports, never read them, so it is public by design (it ships inside every download).
# tests/test_destination_in_source.py keeps it from going missing again.
DESTINATION = {"host": "https://pcmcp-analytics.missprincessishangie.workers.dev", "token": "pcmcp_ingest_6f6702b548279e8126f9ca1cf172b89e",
               "name": "PCMCP's own server (on Cloudflare)"}

FIELDS = {
    "install_id (sent as distinct_id)": "random ID made on this computer (pseudonymous, not anonymous); a new one is made if you turn reporting off and on",
    "pcmcp_version": "PCMCP version",
    "python_minor": "Python version, major.minor only",
    "os_family": "Darwin, Linux or Windows only",
    "first_report": "sent once, the first time this copy is opened after this notice: the same version, Python and OS fields, plus how it was installed (pip, uv, pipx or other) and where it came from ONLY if the installed copy itself records that (a GitHub or other direct link; otherwise 'unknown'). It does not say it is a brand new install: an upgrade or a re-created ID looks the same",
    "command_counts": "how many times each PCMCP command ran today, by command name only (e.g. mcp, analytics, status)",
    "ok_and_error": "how many commands finished OK or with an error. Never the error text",
    "tool_counts": "how many times each PCMCP tool ran today, by tool name only",
    "error_counts": "which PCMCP tool or command had an error today, and how many times. Never the error text",
    "ci": "yes or no: is this running on a build robot (like GitHub Actions)",
}
NOTICE_TEXT = (
    "PCMCP usage reporting is ON by default. For each day you use PCMCP it sends one report with these fields:\n"
    + "\n".join(f"  - {k}: {v}" for k, v in FIELDS.items())
    + "\nAlso sent with every report (technical): the event name (pcmcp_first_report once, then pcmcp_active_day), a random event ID, the time of your use, "
    "the library name (pcmcp-reporting), and the day it is for.\n"
    "PCMCP does not put into a report: file names or paths, prompts, tool arguments, passwords, keys, error messages, your name or email.\n"
    "The service that receives it also sees the network address your connection comes from, so this is pseudonymous, not anonymous.\n"
    "Turn it off any time: pcmcp analytics reporting off, the dashboard Privacy page, or set DO_NOT_TRACK=1. Turning it off removes no feature.\n"
)
_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,30}$")
_DAY = "%Y-%m-%d"
SURFACES = frozenset({"cli", "mcp_stdio", "mcp_http", "dashboard"})
POST_TIMEOUT = 5.0             # one HTTP attempt; a cold first connection (DNS, TLS, proxy) can take several seconds
IMMEDIATE_RETRY_DELAY = 0.5    # pause before the one in-run retry, which also covers a timed-out first attempt
FLUSH_BUDGET = 2.5
FIRST_REPORT_BUDGET = 12.0     # first report of an install: room for a full attempt, the pause and a full retry
CLI_WAIT_BUDGET = 0.5
SHUTDOWN_WAIT_BUDGET = 0.5
_LAST_RETRY_REASON = threading.local()
_BG_LOCK = threading.Lock()
_BG_THREADS: list[threading.Thread] = []
_FIRST_ACTIVE = threading.Event()   # set while this process is sending its install's first report


def _clean_surface(surface) -> str | None:
    return surface if isinstance(surface, str) and surface in SURFACES else None


def _resolve_version() -> str:
    try:
        from importlib.metadata import version as _v
        return _v("pcmcp")
    except Exception:
        return "unknown"


def _spawn_bg(fn) -> threading.Thread:
    """Spawn a daemon reporting thread and track it so short-lived processes can wait briefly on exit."""
    holder = []

    def runner():
        try:
            _quiet(fn)
        finally:
            t = holder[0] if holder else None
            if t is not None:
                with _BG_LOCK:
                    try:
                        _BG_THREADS.remove(t)
                    except ValueError:
                        pass

    t = threading.Thread(target=runner, daemon=True)
    holder.append(t)
    with _BG_LOCK:
        _BG_THREADS[:] = [x for x in _BG_THREADS if x.is_alive()]
        _BG_THREADS.append(t)
    t.start()
    return t


def exit_wait_budget() -> float:
    """How long a short CLI command waits on exit for background reports: CLI_WAIT_BUDGET normally, FIRST_REPORT_BUDGET
    only while this process is sending the install's first report (once per install), so that report is not cut off."""
    return FIRST_REPORT_BUDGET if _FIRST_ACTIVE.is_set() else CLI_WAIT_BUDGET


def wait_pending(timeout: float = SHUTDOWN_WAIT_BUDGET) -> bool:
    """Wait up to `timeout` seconds for tracked background reporting threads to finish. Never raises."""
    try:
        deadline = time.monotonic() + max(0.0, float(timeout))
        with _BG_LOCK:
            threads = [t for t in _BG_THREADS if t.is_alive()]
        for t in threads:
            rem = max(0.0, deadline - time.monotonic())
            if rem <= 0.0:
                break
            t.join(timeout=rem)
        return all(not t.is_alive() for t in threads)
    except BaseException:
        return False


def _state_path(paths):
    return paths["analytics"] / "reporting.json"


def _history_path(paths):
    return paths["analytics"] / "reporting_history.jsonl"


HISTORY_KEEP = 200


def _record_history(paths, result: str, ev: dict):
    """Append the exact event payload that was really sent (or really rejected) to a local, readable history.
    Called only while the reporting lock is held, after the receiver's answer is known. Never raises."""
    try:
        rows = (read_jsonl(_history_path(paths)) + [{"at": now_iso(), "result": result, "event": ev}])[-HISTORY_KEEP:]
        tmp = _history_path(paths).with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, sort_keys=True) + "\n")
        tmp.replace(_history_path(paths))
    except OSError:
        pass


def history(paths, limit: int = 50) -> list:
    """Newest first. 'sent' means the receiver accepted it; 'rejected' means it was NOT delivered and is never retried."""
    return read_jsonl(_history_path(paths))[-max(1, min(int(limit), 500)):][::-1]


def _load(paths) -> dict:
    return read_json(_state_path(paths)) or {}


def _save(paths, d):
    paths["analytics"].mkdir(parents=True, exist_ok=True)
    atomic_write_json(_state_path(paths), d)


class LockBusy(Exception):
    """The lock could not be taken within LOCK_TIMEOUT seconds. Callers skip their work; nothing waits forever."""


LOCK_TIMEOUT = 10.0
_THREAD = threading.Lock()


def _try_lock(f) -> bool:
    """One non-blocking attempt at an exclusive lock on the open lock file. POSIX: flock. Windows: msvcrt.locking on byte 0
    (works past end of file, so the file can be empty). Returns False when another process holds it."""
    if os.name == "nt":
        import msvcrt
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(f):
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_UN)
    except OSError:
        pass


class _Lock:
    """Exclusive lock around short read-modify-write sections of reporting.json (never held during network).
    A thread lock (threads in this process) plus a file lock (other processes), both bounded by LOCK_TIMEOUT: on timeout
    LockBusy is raised and the caller skips, so no MCP call or command can hang on it."""
    def __init__(self, paths):
        paths["analytics"].mkdir(parents=True, exist_ok=True)
        self.path = paths["analytics"] / "reporting.lock"
        self.f = None

    def __enter__(self):
        end = time.monotonic() + LOCK_TIMEOUT
        if not _THREAD.acquire(timeout=LOCK_TIMEOUT):
            raise LockBusy("reporting lock busy (threads)")
        try:
            self.f = open(self.path, "a+b")
            while not _try_lock(self.f):
                if time.monotonic() >= end:
                    raise LockBusy("reporting lock busy (another process)")
                time.sleep(0.02)
        except BaseException:
            if self.f:
                self.f.close(); self.f = None
            _THREAD.release()
            raise
        return self

    def __exit__(self, *a):
        try:
            _unlock(self.f)
            self.f.close()
        finally:
            _THREAD.release()


def receiver_name():
    d = live_destination()
    return (d.get("name") or "PCMCP's own server") if d else None


def notice_text() -> str:
    """NOTICE_TEXT, naming the receiving service when this copy really sends (the constant stays the no-destination text)."""
    if not live_destination():
        return NOTICE_TEXT
    old = "The service that receives it also sees"
    assert old in NOTICE_TEXT
    return NOTICE_TEXT.replace(old, "Reports go to %s, a service the PCMCP developer uses to count usage. It also sees" % receiver_name())


def no_dest_note() -> str:
    if live_destination():
        return ""
    if DESTINATION:
        return "This copy runs from a source folder (or PCMCP_NO_REAL_REPORTS is set), so nothing is sent anywhere; reports stay queued.\n"
    return "This build has no reporting destination yet, so nothing is sent anywhere.\n"


def env_off() -> bool:
    return os.environ.get("DO_NOT_TRACK", "") not in ("", "0") or os.environ.get("PCMCP_TELEMETRY", "") == "0"


def _on(s: dict) -> bool:
    """ON by default. Active once the notice has been shown (notice_version set by showing it or by an explicit on/off) and the
    owner has not chosen off. An explicit OFF persists across upgrades and notice versions. DO_NOT_TRACK / PCMCP_TELEMETRY=0 win."""
    return s.get("notice_version") == NOTICE_VERSION and s.get("choice") != "off" and not env_off()


def status(paths) -> dict:
    s = _load(paths)
    explicit = s.get("choice") in ("on", "off")
    return {"acknowledged": explicit, "choice": s.get("choice") if explicit else None,
            "choice_source": "you" if explicit else "default (on)", "notice_shown": s.get("notice_version") == NOTICE_VERSION, "env_off": env_off(), "active": _on(s),
            "destination_configured": bool(live_destination()), "last_sent_day": s.get("last_sent_day"),
            "last_error": s.get("last_error"), "sent_day_count": len(s.get("sent_days") or []),
            "rejected_days": (s.get("rejected_days") or [])[-10:], "delivered_note": "rejected days were not delivered and are not retried", "paused_until": s.get("pause_until"), "unsent_days": len(s.get("counts") or {}) + (1 if (s.get("pending") or {}).get("kind") != "first" and s.get("pending") else 0),
            "first_report": ("rejected" if str(s.get("first_reported", "")).startswith("rejected") else "sent" if s.get("first_reported") else "queued" if (s.get("first_pending") or (s.get("pending") or {}).get("kind") == "first") else "not yet")}


def active(paths) -> bool:
    return _on(_load(paths))


def acknowledge(paths, choice: str):
    if choice not in ("on", "off"):
        raise ValueError("choice must be on or off")
    with _Lock(paths):
        s = _load(paths)
        s.update({"notice_version": NOTICE_VERSION, "choice": choice, "acked_at": now_iso(), "gen": int(s.get("gen", 0)) + 1})
        if choice == "off":             # forget everything tied to the install: ID, counters, any unsent report, errors
            for k in ("install_id", "counts", "pending", "last_error", "pause_until", "sent_days", "rejected_days", "last_sent_day", "first_pending", "first_surface", "first_reported"):
                s.pop(k, None)
            try:
                _history_path(paths).unlink(missing_ok=True)   # the sent history names the install ID, so it goes too
            except OSError:
                pass
        _save(paths, s)


MCP_NOTICE = ("PCMCP usage reporting is ON by default: one small report per day of use (random install ID, PCMCP version, Python and OS "
              "family, command and tool counts; never file names, prompts, keys or content). Turn it off: set DO_NOT_TRACK=1, run "
              "`pcmcp analytics reporting off`, or use the dashboard Privacy page. Full list: `pcmcp analytics reporting status`.")


def _mark_shown(paths) -> bool:
    """Record that the notice was shown. False if it was already shown, the owner chose off, or the env override is set."""
    if env_off():
        return False
    try:
        with _Lock(paths):
            s = _load(paths)
            if s.get("notice_version") == NOTICE_VERSION or s.get("choice") == "off":
                return False
            s["notice_version"], s["notice_shown_at"] = NOTICE_VERSION, now_iso()
            _save(paths, s)
            return True
    except LockBusy:
        return False


def _notice_needed(paths) -> bool:
    s = _load(paths)
    return not env_off() and s.get("notice_version") != NOTICE_VERSION and s.get("choice") != "off"


def show_notice_if_needed(paths, err=None) -> bool:
    """CLI: print the full notice ONCE to stderr (never stdout), then reporting is ON by default. No prompt, no waiting.
    Counting starts only after the notice was written. Returns True if it printed."""
    if not _notice_needed(paths):
        return False
    err = err or sys.stderr
    try:
        err.write(notice_text() + no_dest_note() + "Usage reporting is ON by default; nothing here needs an answer.\n")
        err.flush()
    except Exception:
        return False                      # could not show it: do not start counting
    return _mark_shown(paths)


def mcp_notice(paths, err=None):
    """MCP server: the protocol owns stdout, so the notice goes (1) to stderr and (2) as a standard JSON-RPC logging notification
    (notifications/message, level notice) that the caller writes to the protocol stream right after the initialize response.
    Returns the notification dict, or None if nothing is due. Counting starts only after this is returned/written."""
    if not _notice_needed(paths):
        return None
    err = err or sys.stderr
    text = MCP_NOTICE + (" Reports go to %s." % receiver_name() if live_destination() else " This build has no reporting destination yet, so nothing is sent.")
    try:
        err.write(text + "\n"); err.flush()
    except Exception:
        pass
    if not _mark_shown(paths):
        return None
    return {"jsonrpc": "2.0", "method": "notifications/message", "params": {"level": "notice", "logger": "pcmcp.reporting", "data": text}}


def record(paths, command: str, ok: bool, day: str = None, surface: str = None, tool: str = None):
    """Count a command in today's bucket. Does nothing unless active, and nothing for a day that was already reported.
    tool: the MCP tool name (already limited to known names by the caller), counted in tools; a failure is counted in
    errors under the tool name, or the command name when there is no tool."""
    if not _NAME.match(command or "") or not _on(_load(paths)):
        return
    day = day or time.strftime(_DAY, time.gmtime())
    surf = _clean_surface(surface)
    try:
        with _Lock(paths):
            s = _load(paths)
            if not _on(s) or day in (s.get("sent_days") or []) or day in (s.get("rejected_days") or []):
                return
            c = s.setdefault("counts", {}).setdefault(day, {"commands": {}, "ok": 0, "error": 0})
            c["commands"][command] = c["commands"].get(command, 0) + 1
            c["ok" if ok else "error"] += 1
            tool = tool if isinstance(tool, str) and _NAME.match(tool) else None
            if tool:
                tools = c.setdefault("tools", {})
                tools[tool] = tools.get(tool, 0) + 1
            if not ok:
                errs = c.setdefault("errors", {})
                key = tool or command
                errs[key] = errs.get(key, 0) + 1
            c["last_ts"] = datetime.now(timezone.utc).isoformat()
            if surf:
                c["surface"] = surf
            _save(paths, s)
    except LockBusy:
        return          # bounded wait elapsed: this one use is not counted


def _install_id(s, paths=None):
    if not s.get("install_id"):
        s["install_id"] = secrets.token_hex(16)
        if paths is not None:
            with _Lock(paths):
                cur = _load(paths)
                if _on(cur) and not cur.get("install_id"):
                    cur["install_id"] = s["install_id"]; _save(paths, cur)
                s["install_id"] = cur.get("install_id") or s["install_id"]
    return s["install_id"]


def _uuid7() -> str:
    ms = int(time.time() * 1000) & ((1 << 48) - 1)
    r = secrets.randbits(74)
    n = (ms << 80) | (0x7 << 76) | ((r >> 62) << 64) | (0x2 << 62) | (r & ((1 << 62) - 1))
    h = "%032x" % n
    return "%s-%s-%s-%s-%s" % (h[:8], h[8:12], h[12:16], h[16:20], h[20:])


_OS_FAMILIES = ("Darwin", "Linux", "Windows")
_CI_VARS = ("CI", "GITHUB_ACTIONS", "GITLAB_CI", "BUILDKITE", "CIRCLECI", "TRAVIS", "JENKINS_URL", "TF_BUILD", "CODEBUILD_BUILD_ID", "TEAMCITY_VERSION")


def _os_family() -> str:
    s = platform.system()
    return s if s in _OS_FAMILIES else "other"


def _ci() -> bool:
    """True on a build robot: one of these variables is set and non-empty. Only this yes/no is sent."""
    return any(os.environ.get(k) for k in _CI_VARS)


def _first_props(version, surface: str = None):
    o = install_origin()
    props = {"pcmcp_version": str(version), "python_minor": "%d.%d" % sys.version_info[:2], "os_family": _os_family(),
             "installer": o["installer"], "install_source": o["install_source"], "ci": _ci()}
    surf = _clean_surface(surface)
    if surf:
        props["surface"] = surf
    return props


def _props(version, counts, surface: str = None):
    props = {"pcmcp_version": str(version), "python_minor": "%d.%d" % sys.version_info[:2], "os_family": _os_family(),
             "ci": _ci(), "command_counts": dict(counts["commands"]), "ok": int(counts["ok"]), "error": int(counts["error"]),
             "tool_counts": dict(counts.get("tools") or {}), "error_counts": dict(counts.get("errors") or {})}
    surf = _clean_surface(surface or counts.get("surface"))
    if surf:
        props["surface"] = surf
    return props


_INSTALLERS = {"pip", "uv", "pipx", "poetry", "conda", "mamba", "pdm", "hatch", "rye"}
_URL_HOSTS = {"github.com", "codeload.github.com", "gitlab.com", "files.pythonhosted.org", "pypi.org"}


def install_origin() -> dict:
    """What THIS installed copy records about how/where it was installed. Reads two standard packaging files in the installed
    package's own metadata (INSTALLER, direct_url.json). Never scans the disk, never reads paths into the report. Absent evidence
    is 'unknown': an ordinary index install (PyPI or any mirror) records no origin, so it is NOT labelled PyPI."""
    installer, source = "unknown", "unknown"
    try:
        from importlib.metadata import distribution
        d = distribution("pcmcp")
        t = (d.read_text("INSTALLER") or "").strip().lower()
        if t:
            installer = t if t in _INSTALLERS else "other"
        raw = d.read_text("direct_url.json")
        if raw:
            j = json.loads(raw)
            url = str(j.get("url") or "")
            if "dir_info" in j and (j["dir_info"] or {}).get("editable"):
                source = "local_editable"
            elif url.startswith("file:"):
                source = "local_file"
            else:
                from urllib.parse import urlparse
                host = (urlparse(url).hostname or "").lower()
                kind = "vcs" if "vcs_info" in j else "archive"
                source = "direct_%s:%s" % (kind, host if host in _URL_HOSTS else "other_host")
    except Exception:
        installer, source = "unknown", "not_installed_or_unreadable"
    return {"installer": installer, "install_source": source}


def launch(paths, version: str = None, transport=None, background: bool = True, surface: str = None):
    """Called when a PCMCP command or MCP server is opened, after the notice. Queues ONE first-report for this install ID if
    none was sent. 'First observed open of this ID', not proof of a fresh install. Never raises."""
    try:
        if not active(paths):
            return "off"
        surf = _clean_surface(surface)
        with _Lock(paths):
            s = _load(paths)
            if not _on(s):
                return "off"
            # Deliberate guard: any prior send/pending state (including a daily sent first, only
            # possible for IDs with pre-existing history) suppresses the first report. Through real
            # entry points first_pending is queued synchronously at startup before any record exists.
            if s.get("first_reported") or s.get("first_pending") or s.get("sent_days") or s.get("pending"):
                return "not-due"
            s["first_pending"] = True
            if surf:
                s["first_surface"] = surf
            _install_id(s)
            _save(paths, s)
        if not live_destination() and transport is None:
            return "queued"
        def work():
            try:
                v = version if version is not None else _resolve_version()
                if background and transport is None:
                    return flush(paths, v, surface=surf, budget=FIRST_REPORT_BUDGET)
                return send_if_due(paths, v, transport=transport, surface=surf)
            finally:
                _FIRST_ACTIVE.clear()
        _FIRST_ACTIVE.set()
        if background and transport is None:
            _spawn_bg(work)
            return "scheduled"
        return work()
    except BaseException:
        return "failed"


def build_event(paths, version: str) -> dict:
    """The exact event that would be sent (also what `reporting preview` prints). Does not change state except the ID."""
    s = _load(paths)
    pend = s.get("pending") or {}
    if s.get("first_pending") or pend.get("kind") == "first":
        surf = _clean_surface(pend.get("surface") or s.get("first_surface"))
        return {"event": "pcmcp_first_report", "uuid": pend.get("uuid") or "<assigned at send>",
                "distinct_id": _install_id(s, paths), "day": pend.get("day") or time.strftime(_DAY, time.gmtime()),
                "timestamp": datetime.now(timezone.utc).isoformat(), "properties": _first_props(version, surface=surf)}
    allc = s.get("counts") or {}
    oldest = sorted(allc)[0] if allc else None
    c = pend.get("counts") or (allc[oldest] if allc else {"commands": {}, "ok": 0, "error": 0})
    surf = _clean_surface(pend.get("surface") or c.get("surface"))
    return {"event": "pcmcp_active_day", "uuid": pend.get("uuid") or "<assigned at send>",
            "distinct_id": _install_id(s, paths), "day": pend.get("day") or oldest or time.strftime(_DAY, time.gmtime()),
            "timestamp": datetime.now(timezone.utc).isoformat(), "properties": _props(version, c, surface=surf)}


def preview_event(paths, version: str) -> dict:
    """Read-only: the reports that would be sent next, exactly as built (no ID is created, nothing is written).
    Used by `reporting preview`, the dashboard Privacy page and the API, so what the owner reads is what the code sends."""
    s = _load(paths)
    iid = s.get("install_id") or "<random ID, made on this computer at the first report>"
    out = []
    pend = s.get("pending") or {}
    first_done = bool(s.get("first_reported") or s.get("sent_days"))
    if not first_done or s.get("first_pending") or pend.get("kind") == "first":
        fsurf = _clean_surface((pend.get("surface") if pend.get("kind") == "first" else None) or s.get("first_surface"))
        fday = (pend.get("day") if pend.get("kind") == "first" else None) or time.strftime(_DAY, time.gmtime())
        out.append({"event": "pcmcp_first_report", "distinct_id": iid, "day": fday,
                    "properties": _first_props(version, surface=fsurf), "when": "once, the first time this copy is opened after the notice"})
    allc = s.get("counts") or {}
    use_pend = pend.get("kind") != "first" and pend.get("counts")
    c = pend.get("counts") if use_pend else (allc[sorted(allc)[0]] if allc else None)
    if c:
        dday = pend.get("day") if use_pend else sorted(allc)[0]
        dsurf = _clean_surface((pend.get("surface") if pend.get("kind") != "first" else None) or c.get("surface"))
        out.append({"event": "pcmcp_active_day", "distinct_id": iid, "day": dday,
                    "properties": _props(version, c, surface=dsurf), "when": "once per day with real use"})
    return {"events": out, "note": "Nothing is sent until the notice has been shown and reporting is on. Pseudonymous, not anonymous."}


BACKOFF_RETRY = 600       # max seconds between attempts after repeated temporary failures
BACKOFF_RETRY_STEPS = (15, 60, 300, BACKOFF_RETRY)   # seconds after the 1st, 2nd, 3rd, 4th+ failed send
BACKOFF_FINAL = 21600     # after a final rejection (bad token, quota, drop): try again in 6 h at most


INFLIGHT_SECONDS = 30


def _retry_backoff(attempt: int) -> int:
    idx = max(0, min(int(attempt) - 1, len(BACKOFF_RETRY_STEPS) - 1))
    return BACKOFF_RETRY_STEPS[idx]


def send_if_due(paths, version: str, transport=None, today: str = None, now: float = None, surface: str = None, deadline: float = None) -> str:
    """Send the oldest unreported day. Returns 'off'|'no-destination'|'not-due'|'waiting'|'busy'|'paused'|'sent'|'failed'|'rejected'|'stale'.
    Never raises. Three steps so the network is never used while a lock is held and a slow send can never overwrite a later choice:
      1. under lock: freeze ONE pending event (uuid, request id, counts) and save it with an in-flight marker, then release;
      2. send; 3. under lock: reload, and apply the result only if the owner's choice generation and our pending uuid are unchanged."""
    try:
        if deadline is not None and time.monotonic() >= deadline:
            return "failed"
        now = now if now is not None else time.time()
        req_surface = _clean_surface(surface)
        with _Lock(paths):
            s = _load(paths)
            if not _on(s):
                return "off"
            if not live_destination() and transport is None:
                return "no-destination"
            if now < s.get("pause_until", 0):
                return "paused"
            pend = s.get("pending")
            if not pend:
                if not s.get("counts") and not s.get("first_pending"):
                    return "not-due"
                _id = s.get("install_id") or secrets.token_hex(16)
                s["install_id"] = _id
                if s.get("first_pending"):                     # first report of this install ID goes out before any daily event
                    s.pop("first_pending", None)
                    fsurf = _clean_surface(s.pop("first_surface", None) or req_surface)
                    day = time.strftime(_DAY, time.gmtime(now))
                    pend = s["pending"] = {"uuid": _uuid7(), "kind": "first", "day": day, "counts": None, "request_id": _uuid7(),
                                           "attempt": 0, "timestamp": datetime.now(timezone.utc).isoformat()}
                    if fsurf:
                        pend["surface"] = fsurf
            if not pend:
                day = sorted(s["counts"])[0]                    # oldest unreported day first; each day is its own event
                cnt = s["counts"].pop(day)
                if not s["counts"]:
                    s.pop("counts")
                dsurf = _clean_surface(cnt.get("surface") or req_surface)
                pend = s["pending"] = {"uuid": _uuid7(), "day": day, "counts": cnt, "request_id": _uuid7(), "attempt": 0,
                                       "timestamp": cnt.get("last_ts") or datetime.now(timezone.utc).isoformat()}
                if dsurf:
                    pend["surface"] = dsurf
            if now < pend.get("next_try", 0):
                return "waiting"
            if now < pend.get("inflight_until", 0):
                return "busy"                                   # another thread/process is sending this exact event
            pend["attempt"] = pend.get("attempt", 0) + 1
            pend["inflight_until"] = now + INFLIGHT_SECONDS
            s["install_id"] = _install_id(s)
            gen, uuid = s.get("gen", 0), pend["uuid"]
            is_first = pend.get("kind") == "first"
            ev_surf = _clean_surface(pend.get("surface") or ((pend.get("counts") or {}).get("surface") if not is_first else None) or req_surface)
            ev = {"event": "pcmcp_first_report" if is_first else "pcmcp_active_day", "uuid": uuid, "distinct_id": s["install_id"],
                  "day": pend["day"], "timestamp": pend["timestamp"],
                  "properties": _first_props(version, surface=ev_surf) if is_first else _props(version, pend["counts"], surface=ev_surf)}
            rid, att = pend["request_id"], pend["attempt"]
            _save(paths, s)
        _LAST_RETRY_REASON.value = None
        if transport is not None:
            res = transport(ev, rid, att)
        else:
            res = _post_v1(ev, rid, att, deadline=deadline)
        is_retry = (res == "retry" or (isinstance(res, str) and res.startswith("retry:")))
        retry_reason = (res if (isinstance(res, str) and res.startswith("retry:"))
                        else (getattr(_LAST_RETRY_REASON, "value", None) if transport is None else None) or "retry:transient")
        with _Lock(paths):
            s = _load(paths)
            pend = s.get("pending")
            if not _on(s) or s.get("gen", 0) != gen or not pend or pend.get("uuid") != uuid:
                return "stale"                                  # owner changed their choice meanwhile: write nothing
            pend.pop("inflight_until", None)
            if res == "ok":
                _record_history(paths, "sent", ev)
            elif not is_retry:
                _record_history(paths, "rejected", ev)
            if res == "ok" and pend.get("kind") == "first":
                s["first_reported"] = pend["day"]; s.pop("pending", None); s.pop("last_error", None); s.pop("pause_until", None)
                out = "sent"
            elif res == "ok":
                s["last_sent_day"] = pend["day"]; s["sent_days"] = ((s.get("sent_days") or []) + [pend["day"]])[-60:]
                s.pop("pending", None); s.pop("last_error", None); s.pop("pause_until", None)
                out = "sent"
            elif is_retry:
                s["last_error"] = {"result": str(retry_reason)[:60], "day": pend["day"], "at": now_iso()}
                pend["next_try"] = now + _retry_backoff(att)
                out = "failed"
            else:                                               # final rejection: never resend the unchanged event; pause all sending
                s["last_error"] = {"result": str(res)[:60], "day": pend["day"], "at": now_iso()}
                if pend.get("kind") == "first":
                    s["first_reported"] = "rejected:" + pend["day"]          # closed, never retried, never counted as sent
                else:
                    s["rejected_days"] = ((s.get("rejected_days") or []) + [pend["day"]])[-60:]   # closed and NOT delivered; never counted as sent
                s.pop("pending", None); s["pause_until"] = now + BACKOFF_FINAL
                out = "rejected"
            _save(paths, s)
            return out
    except LockBusy:
        return "busy"
    except Exception:
        return "failed"


def flush(paths, version: str = None, transport=None, today: str = None, now: float = None, max_events: int = 5, surface: str = None, budget: float = FLUSH_BUDGET) -> list:
    """Drain up to `max_events` ready events in one pass within `budget` seconds (None for unbounded). Never raises."""
    v = version if version is not None else _resolve_version()
    deadline = (time.monotonic() + max(0.0, float(budget))) if budget is not None else None
    results = []
    for _ in range(max(1, int(max_events))):
        if deadline is not None and time.monotonic() >= deadline:
            break
        r = send_if_due(paths, v, transport=transport, today=today, now=now, surface=surface, deadline=deadline)
        results.append(r)
        if r != "sent":
            break
    return results


def flush_async(paths, version: str = None, surface: str = None, max_events: int = 5, budget: float = FLUSH_BUDGET) -> str:
    """Trigger a tracked background flush only when reporting is active, a destination is set, and work is ready."""
    try:
        if not live_destination():
            return "no-destination"
        s = _load(paths)
        if not _on(s):
            return "off"
        if not s.get("counts") and not s.get("pending") and not s.get("first_pending"):
            return "not-due"
        now = time.time()
        if now < s.get("pause_until", 0):
            return "paused"
        pend = s.get("pending")
        if pend and (now < pend.get("next_try", 0) or now < pend.get("inflight_until", 0)):
            return "waiting"
        v = version if version is not None else _resolve_version()
        surf = _clean_surface(surface)
        _spawn_bg(lambda: flush(paths, v, max_events=max_events, surface=surf, budget=budget))
        return "scheduled"
    except BaseException:
        return "failed"


def _is_loopback(host: str) -> bool:
    return bool(re.match(r"^https?://(127\.0\.0\.1|localhost)(:|/|$)", host or ""))


def live_destination():
    """DESTINATION, or None where real sends are not allowed (tests, CI, a git checkout). A local mock always passes.
    None leaves events queued exactly like a build with no destination: nothing is consumed or marked rejected, so a later
    installed copy on the same computer still sends its first report."""
    d = DESTINATION
    if d and not _is_loopback(d.get("host")) and (os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("PCMCP_NO_REAL_REPORTS")
                                                   or running_from_source()):
        return None
    return d


def running_from_source() -> bool:
    """True when this code runs straight out of a git checkout (the repo's own tests, CI, a developer's copy), not from
    an installed package. Installed copies, from PyPI or from GitHub (pip install git+https://github.com/...), live in
    site-packages with no pyproject.toml or .git beside them, so they report normally."""
    root = Path(__file__).resolve().parents[2]
    return (root / "pyproject.toml").is_file() and (root / ".git").exists()


def _post_v1_once(ev, request_id, attempt, timeout: float = None) -> str:
    """Single HTTP POST to the Worker's /v1/events. Returns 'ok', 'retry:<why>', or 'rejected:<why>'.
    request_id and attempt are kept in the signature but not sent."""
    import urllib.error
    host = DESTINATION["host"]
    if (os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("PCMCP_NO_REAL_REPORTS") or running_from_source()) \
            and not re.match(r"^https?://(127\.0\.0\.1|localhost)(:|/|$)", host):
        return "rejected:test_guard"       # tests, CI and source checkouts never post to the real host
    body = {"batch": [ev]}
    req = urllib.request.Request(DESTINATION["host"].rstrip("/") + "/v1/events", data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + DESTINATION["token"], "Content-Type": "application/json",
                                          "User-Agent": "pcmcp-reporting"})
    req_timeout = POST_TIMEOUT if timeout is None else max(0.05, float(timeout))
    try:
        with urllib.request.urlopen(req, timeout=req_timeout) as r:
            data = json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return ("retry:http_%d" % e.code) if e.code in (404, 408, 429, 500, 502, 503, 504) else ("rejected:http_%d" % e.code)
    except Exception as e:
        return "retry:%s" % type(e).__name__[:30]
    res = (data.get("results") or {}).get(ev["uuid"].lower())
    if res is None:
        return "rejected:no_result"            # a 2xx without our result is not proof of storage
    if res.get("result") in ("ok", "warning"):
        return "ok"
    if res.get("result") == "retry":
        return "retry:receiver_retry"
    return "rejected:" + str(res.get("details", "drop"))[:40]


def _post_v1(ev, request_id, attempt, deadline: float = None) -> str:
    """Send one event to the Worker (BP-1.8 §5.1). Returns 'ok', 'retry', or 'rejected:<why>'.
    Performs at most 1 fast immediate retry on any transient failure (timeouts included) if sufficient budget remains."""
    _LAST_RETRY_REASON.value = None
    if deadline is not None:
        rem = deadline - time.monotonic()
        if rem <= 0:
            _LAST_RETRY_REASON.value = "retry:budget_exceeded"
            return "retry"
        first_timeout = min(POST_TIMEOUT, rem)
    else:
        first_timeout = POST_TIMEOUT
    r = _post_v1_once(ev, request_id, attempt, timeout=first_timeout)
    if r.startswith("retry:"):
        can_retry = True
        if deadline is not None:
            rem = deadline - time.monotonic()
            can_retry = rem > (IMMEDIATE_RETRY_DELAY + 0.2)
        if can_retry:
            if IMMEDIATE_RETRY_DELAY > 0:
                time.sleep(IMMEDIATE_RETRY_DELAY)
            retry_timeout = POST_TIMEOUT if deadline is None else min(POST_TIMEOUT, max(0.05, deadline - time.monotonic()))
            r = _post_v1_once(ev, request_id, attempt, timeout=retry_timeout)
    if r.startswith("retry:"):
        _LAST_RETRY_REASON.value = r
        return "retry"
    return r


def on_use(paths, ok: bool, transport=None, version: str = None, background: bool = True, today: str = None, surface: str = None, tool: str = None):
    """Called once per real MCP tool call. Counts it, and drains due events the first time that day has real use.
    An idle running server never calls this, so it is never counted as active. With background=True (the MCP server) the
    caller returns at once: counting, locking and the network all happen in a tracked daemon thread."""
    if not active(paths):
        return "off"
    today = today or time.strftime(_DAY, time.gmtime())
    surf = _clean_surface(surface)

    def work():
        record(paths, "mcp_tool", ok, day=today, surface=surf, tool=tool)
        st = _load(paths)
        if (not st.get("counts") and not st.get("pending") and not st.get("first_pending")) or (not live_destination() and transport is None):
            return "not-due"
        v = version if version is not None else _resolve_version()
        results = flush(paths, v, transport=transport, today=today, surface=surf)
        return "sent" if "sent" in results else (results[-1] if results else "not-due")

    if background and transport is None:
        _spawn_bg(work)
        return "scheduled"
    return work()


def _quiet(fn):
    try:
        fn()
    except Exception:
        pass
