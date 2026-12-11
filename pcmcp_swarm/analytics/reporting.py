"""Usage reporting for PCMCP: ON by default after a first-run notice, with a clear OFF.

Notice gate: nothing is counted, queued or sent, and no network code runs, until the notice for this NOTICE_VERSION has been
shown on this computer. The CLI writes it once to stderr; the MCP server writes it to stderr and sends a
notifications/message logging notification right after the initialize reply (so an AI app that hides stderr may still show
it). Showing it is what turns reporting ON by default; there is no prompt and no waiting. An explicit OFF (CLI, dashboard
Privacy page) persists and clears all pending data; DO_NOT_TRACK=1 or PCMCP_TELEMETRY=0 override everything with no notice.
Sending: one event per UTC day of real use (an idle running server is never counted). The pending event is saved before the
network call, with a thread lock plus a file lock (each bounded at 10 s). A temporary failure is retried at most every
BACKOFF_RETRY seconds with the same event ID (the receiver drops duplicates); a final rejection (bad token, quota, drop)
closes that day as rejected, never counts it as sent, and pauses sending for BACKOFF_FINAL seconds. Destination is a constant
that is None unless a provider has been deliberately configured and reviewed; with None nothing is sent anywhere.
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
from datetime import datetime, timezone

from ..util import atomic_write_json, now_iso, read_json, read_jsonl

NOTICE_VERSION = 2
# Set when a provider is approved, e.g. {"host": "https://us.i.posthog.com", "token": "<write-only project token>", "name": "PostHog (US cloud)"}.
DESTINATION = None

FIELDS = {
    "install_id (sent as distinct_id)": "random ID made on this computer (pseudonymous, not anonymous); a new one is made if you turn reporting off and on",
    "pcmcp_version": "PCMCP version",
    "python_minor": "Python version, major.minor only",
    "os_family": "Darwin, Linux or Windows only",
    "first_report": "sent once, the first time this copy is opened after this notice: the same version, Python and OS fields, plus how it was installed (pip, uv, pipx or other) and where it came from ONLY if the installed copy itself records that (a GitHub or other direct link; otherwise 'unknown'). It does not say it is a brand new install: an upgrade or a re-created ID looks the same",
    "command_counts": "how many times each PCMCP command ran today, by command name only (e.g. mcp, analytics, status)",
    "ok_and_error": "how many commands finished OK or with an error. Never the error text",
}
NOTICE_TEXT = (
    "PCMCP usage reporting is ON by default. For each day you use PCMCP it sends one report with these fields:\n"
    + "\n".join(f"  - {k}: {v}" for k, v in FIELDS.items())
    + "\nAlso sent with every report (technical): the event name (pcmcp_first_report once, then pcmcp_active_day), a random event ID, the time of your use, "
    "the library name (pcmcp-reporting), and the request ID, attempt number and headers the receiving service requires.\n"
    "PCMCP does not put into a report: file names or paths, prompts, tool arguments, passwords, keys, error messages, your name or email.\n"
    "The service that receives it also sees the network address your connection comes from, so this is pseudonymous, not anonymous.\n"
    "Turn it off any time: pcmcp analytics reporting off, the dashboard Privacy page, or set DO_NOT_TRACK=1. Turning it off removes no feature.\n"
)
_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,30}$")
_DAY = "%Y-%m-%d"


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
    return (DESTINATION.get("name") or "PostHog") if DESTINATION else None


def notice_text() -> str:
    """NOTICE_TEXT, naming the receiving service once a destination is set (the constant stays the no-destination text)."""
    if not DESTINATION:
        return NOTICE_TEXT
    old = "The service that receives it also sees"
    assert old in NOTICE_TEXT
    return NOTICE_TEXT.replace(old, "Reports go to %s, a service the PCMCP developer uses to count usage. It also sees" % receiver_name())


def no_dest_note() -> str:
    return "" if DESTINATION else "This build has no reporting destination yet, so nothing is sent anywhere.\n"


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
            "destination_configured": bool(DESTINATION), "last_sent_day": s.get("last_sent_day"),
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
            for k in ("install_id", "counts", "pending", "last_error", "pause_until", "sent_days", "rejected_days", "last_sent_day", "first_pending", "first_reported"):
                s.pop(k, None)
            try:
                _history_path(paths).unlink(missing_ok=True)   # the sent history names the install ID, so it goes too
            except OSError:
                pass
        _save(paths, s)


MCP_NOTICE = ("PCMCP usage reporting is ON by default: one small report per day of use (random install ID, PCMCP version, Python and OS "
              "family, command counts; never file names, prompts, keys or content). Turn it off: set DO_NOT_TRACK=1, run "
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


def mcp_notice(paths, err=None, out=None):
    """MCP server: the protocol owns stdout, so the notice goes (1) as a standard JSON-RPC logging notification
    (notifications/message, level notice) written to `out` (the protocol stream, right after the initialize response)
    and (2) best-effort to stderr. When `out` is provided, notice_version is marked shown only after the JSON-RPC
    notification writes and flushes cleanly to `out`. Returns the notification dict, or None if nothing is due or
    writing to `out` failed."""
    if not _notice_needed(paths):
        return None
    err = err or sys.stderr
    text = MCP_NOTICE + (" Reports go to %s." % receiver_name() if DESTINATION else " This build has no reporting destination yet, so nothing is sent.")
    note = {"jsonrpc": "2.0", "method": "notifications/message", "params": {"level": "notice", "logger": "pcmcp.reporting", "data": text}}
    if out is not None:
        try:
            out.write(json.dumps(note) + "\n")
            out.flush()
        except Exception:
            return None
    try:
        err.write(text + "\n"); err.flush()
    except Exception:
        pass
    if not _mark_shown(paths):
        return None
    return note


def record(paths, command: str, ok: bool, day: str = None):
    """Count a command in today's bucket. Does nothing unless active, and nothing for a day that was already reported."""
    if not _NAME.match(command or "") or not _on(_load(paths)):
        return
    day = day or time.strftime(_DAY, time.gmtime())
    try:
        with _Lock(paths):
            s = _load(paths)
            if not _on(s) or day in (s.get("sent_days") or []) or day in (s.get("rejected_days") or []):
                return
            c = s.setdefault("counts", {}).setdefault(day, {"commands": {}, "ok": 0, "error": 0})
            c["commands"][command] = c["commands"].get(command, 0) + 1
            c["ok" if ok else "error"] += 1
            c["last_ts"] = datetime.now(timezone.utc).isoformat()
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


def _first_props(version):
    o = install_origin()
    return {"pcmcp_version": str(version), "python_minor": "%d.%d" % sys.version_info[:2], "os_family": platform.system(),
            "installer": o["installer"], "install_source": o["install_source"], "$geoip_disable": True, "$lib": "pcmcp-reporting"}


def _props(version, counts):
    return {"pcmcp_version": str(version), "python_minor": "%d.%d" % sys.version_info[:2], "os_family": platform.system(),
            "command_counts": dict(counts["commands"]), "ok": int(counts["ok"]), "error": int(counts["error"]),
            "$geoip_disable": True, "$lib": "pcmcp-reporting"}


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


def launch(paths, version: str = None, transport=None, background: bool = True):
    """Called when a PCMCP command or MCP server is opened, after the notice. Queues ONE first-report for this install ID if
    none was sent. 'First observed open of this ID', not proof of a fresh install. Never raises."""
    try:
        if not active(paths):
            return "off"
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
            _install_id(s)
            _save(paths, s)
        if not DESTINATION and transport is None:
            return "queued"
        def work():
            v = version
            if v is None:
                try:
                    from importlib.metadata import version as _v
                    v = _v("pcmcp")
                except Exception:
                    v = "unknown"
            return send_if_due(paths, v, transport=transport)
        if background and transport is None:
            threading.Thread(target=lambda: _quiet(work), daemon=True).start()
            return "scheduled"
        return work()
    except BaseException:
        return "failed"


def build_event(paths, version: str) -> dict:
    """The exact event that would be sent (also what `reporting preview` prints). Does not change state except the ID."""
    s = _load(paths)
    if s.get("first_pending") or (s.get("pending") or {}).get("kind") == "first":
        return {"event": "pcmcp_first_report", "uuid": (s.get("pending") or {}).get("uuid") or "<assigned at send>",
                "distinct_id": _install_id(s, paths), "timestamp": datetime.now(timezone.utc).isoformat(),
                "options": {"process_person_profile": False}, "properties": _first_props(version)}
    allc = s.get("counts") or {}
    c = (s.get("pending") or {}).get("counts") or (allc[sorted(allc)[0]] if allc else {"commands": {}, "ok": 0, "error": 0})
    return {"event": "pcmcp_active_day", "uuid": (s.get("pending") or {}).get("uuid") or "<assigned at send>",
            "distinct_id": _install_id(s, paths), "timestamp": datetime.now(timezone.utc).isoformat(),
            "options": {"process_person_profile": False}, "properties": _props(version, c)}


def preview_event(paths, version: str) -> dict:
    """Read-only: the reports that would be sent next, exactly as built (no ID is created, nothing is written).
    Used by `reporting preview`, the dashboard Privacy page and the API, so what the owner reads is what the code sends."""
    s = _load(paths)
    iid = s.get("install_id") or "<random ID, made on this computer at the first report>"
    out = []
    first_done = bool(s.get("first_reported") or s.get("sent_days"))
    if not first_done or s.get("first_pending") or (s.get("pending") or {}).get("kind") == "first":
        out.append({"event": "pcmcp_first_report", "distinct_id": iid, "options": {"process_person_profile": False},
                    "properties": _first_props(version), "when": "once, the first time this copy is opened after the notice"})
    allc = s.get("counts") or {}
    pend = s.get("pending") or {}
    c = pend.get("counts") if pend.get("kind") != "first" and pend.get("counts") else (allc[sorted(allc)[0]] if allc else None)
    if c:
        out.append({"event": "pcmcp_active_day", "distinct_id": iid, "options": {"process_person_profile": False},
                    "properties": _props(version, c), "when": "once per day with real use"})
    return {"events": out, "note": "Nothing is sent until the notice has been shown and reporting is on. Pseudonymous, not anonymous."}


BACKOFF_RETRY = 600       # seconds between attempts after a temporary failure
BACKOFF_FINAL = 21600     # after a final rejection (bad token, quota, drop): try again in 6 h at most


INFLIGHT_SECONDS = 30


def send_if_due(paths, version: str, transport=None, today: str = None, now: float = None) -> str:
    """Send the oldest unreported day. Returns 'off'|'no-destination'|'not-due'|'waiting'|'busy'|'paused'|'sent'|'failed'|'rejected'|'stale'.
    Never raises. Three steps so the network is never used while a lock is held and a slow send can never overwrite a later choice:
      1. under lock: freeze ONE pending event (uuid, request id, counts) and save it with an in-flight marker, then release;
      2. send; 3. under lock: reload, and apply the result only if the owner's choice generation and our pending uuid are unchanged."""
    try:
        now = now if now is not None else time.time()
        with _Lock(paths):
            s = _load(paths)
            if not _on(s):
                return "off"
            if not DESTINATION and transport is None:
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
                    day = time.strftime(_DAY, time.gmtime(now))
                    pend = s["pending"] = {"uuid": _uuid7(), "kind": "first", "day": day, "counts": None, "request_id": _uuid7(),
                                           "attempt": 0, "timestamp": datetime.now(timezone.utc).isoformat()}
            if not pend:
                day = sorted(s["counts"])[0]                    # oldest unreported day first; each day is its own event
                cnt = s["counts"].pop(day)
                if not s["counts"]:
                    s.pop("counts")
                pend = s["pending"] = {"uuid": _uuid7(), "day": day, "counts": cnt, "request_id": _uuid7(), "attempt": 0,
                                       "timestamp": cnt.get("last_ts") or datetime.now(timezone.utc).isoformat()}
            if now < pend.get("next_try", 0):
                return "waiting"
            if now < pend.get("inflight_until", 0):
                return "busy"                                   # another thread/process is sending this exact event
            pend["attempt"] = pend.get("attempt", 0) + 1
            pend["inflight_until"] = now + INFLIGHT_SECONDS
            s["install_id"] = _install_id(s)
            gen, uuid = s.get("gen", 0), pend["uuid"]
            is_first = pend.get("kind") == "first"
            ev = {"event": "pcmcp_first_report" if is_first else "pcmcp_active_day", "uuid": uuid, "distinct_id": s["install_id"],
                  "timestamp": pend["timestamp"], "options": {"process_person_profile": False},
                  "properties": _first_props(version) if is_first else _props(version, pend["counts"])}
            rid, att = pend["request_id"], pend["attempt"]
            _save(paths, s)
        res = (transport or _post_v1)(ev, rid, att)
        with _Lock(paths):
            s = _load(paths)
            pend = s.get("pending")
            if not _on(s) or s.get("gen", 0) != gen or not pend or pend.get("uuid") != uuid:
                return "stale"                                  # owner changed their choice meanwhile: write nothing
            pend.pop("inflight_until", None)
            if res == "ok":
                _record_history(paths, "sent", ev)
            elif res not in ("retry",):
                _record_history(paths, "rejected", ev)
            if res == "ok" and pend.get("kind") == "first":
                s["first_reported"] = pend["day"]; s.pop("pending", None); s.pop("last_error", None); s.pop("pause_until", None)
                out = "sent"
            elif res == "ok":
                s["last_sent_day"] = pend["day"]; s["sent_days"] = ((s.get("sent_days") or []) + [pend["day"]])[-60:]
                s.pop("pending", None); s.pop("last_error", None); s.pop("pause_until", None)
                out = "sent"
            elif res == "retry":
                pend["next_try"] = now + BACKOFF_RETRY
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


def _post_v1(ev, request_id, attempt) -> str:
    """PostHog capture v1 (https://posthog.com/docs/api/capture-v1). Returns 'ok', 'retry', or 'rejected:<why>'."""
    import urllib.error
    host = DESTINATION["host"]
    if (os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("PCMCP_NO_REAL_REPORTS")) and not re.match(r"^https?://(127\.0\.0\.1|localhost)(:|/|$)", host):
        return "rejected:test_guard"       # tests and CI never post to a real host, even if a destination is baked in
    now = datetime.now(timezone.utc).isoformat()
    body = {"created_at": now, "batch": [ev]}
    req = urllib.request.Request(DESTINATION["host"].rstrip("/") + "/i/v1/analytics/events", data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + DESTINATION["token"], "Content-Type": "application/json",
                                          "User-Agent": "pcmcp-reporting", "PostHog-Sdk-Info": "pcmcp-reporting/1",
                                          "PostHog-Request-Id": request_id, "PostHog-Attempt": str(attempt), "PostHog-Request-Timestamp": now})
    try:
        with urllib.request.urlopen(req, timeout=3) as r:          # no library retries
            data = json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return "retry" if e.code in (404, 408, 429, 500, 502, 503, 504) else "rejected:http_%d" % e.code
    except Exception:
        return "retry"
    res = (data.get("results") or {}).get(ev["uuid"].lower())
    if res is None:
        return "rejected:no_result"            # a 2xx without our result is not proof of storage
    if res.get("result") in ("ok", "warning"):
        return "ok"
    if res.get("result") == "retry":
        return "retry"
    return "rejected:" + str(res.get("details", "drop"))[:40]


def on_use(paths, ok: bool, transport=None, version: str = None, background: bool = True, today: str = None):
    """Called once per real MCP tool call. Counts it, and sends the day's event the first time that day has real use.
    An idle running server never calls this, so it is never counted as active. With background=True (the MCP server) the
    caller returns at once: counting, locking and the network all happen in a daemon thread."""
    if not active(paths):
        return "off"
    today = today or time.strftime(_DAY, time.gmtime())

    def work():
        record(paths, "mcp_tool", ok, day=today)
        st = _load(paths)
        if (not st.get("counts") and not st.get("pending")) or (not DESTINATION and transport is None):
            return "not-due"
        v = version
        if v is None:
            try:
                from importlib.metadata import version as _v
                v = _v("pcmcp")
            except Exception:
                v = "unknown"
        return send_if_due(paths, v, transport=transport, today=today)

    if background and transport is None:
        threading.Thread(target=lambda: _quiet(work), daemon=True).start()
        return "scheduled"
    return work()


def _quiet(fn):
    try:
        fn()
    except Exception:
        pass
