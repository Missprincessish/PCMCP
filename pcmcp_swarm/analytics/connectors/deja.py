"""AI agents, from deja-vu (https://github.com/vshulcz/deja-vu, MIT licence, by Vladislav Shulcz).

deja-vu indexes the sessions of the AI coding agents on this computer (Claude Code, Codex, Cursor, Copilot, Gemini, ...).
PCMCP does NOT include any deja-vu code. If the owner has installed `deja`, this connector runs it locally
(`deja stats --json`) and stores the totals it reports: sessions and messages per agent and per project, and how often
deja's memory was recalled. Nothing leaves this computer, no transcript text is read or stored, only counts.
Not installed -> the connector says so and how to get it (brew install deja-vu); nothing is made up.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess

from . import Connector, ConnectorError, make_sample, register

_WHERE = ("/opt/homebrew/bin/deja", "/usr/local/bin/deja", os.path.expanduser("~/.local/bin/deja"), os.path.expanduser("~/.cargo/bin/deja"))
_WINDOWS = {"1d", "7d", "30d", "90d", "365d"}


def find_deja():
    """Apps started from the Dock don't get the shell PATH, so the usual install places are checked too."""
    p = shutil.which("deja")
    if p:
        return p
    for c in _WHERE:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def run_stats(window: str, runner=None) -> dict:
    exe = find_deja()
    if not exe:
        raise ConnectorError("deja-vu is not installed on this computer. Install it (macOS: brew install deja-vu; others: "
                             "https://github.com/vshulcz/deja-vu), then press Read now")
    run = runner or (lambda c: subprocess.run(c, capture_output=True, text=True, timeout=180))
    try:
        r = run([exe, "stats", "--json", "--since", window])
    except (OSError, subprocess.SubprocessError) as e:
        raise ConnectorError(f"could not run deja: {e}") from None
    if r.returncode != 0:
        raise ConnectorError("deja stats failed: " + ((r.stderr or r.stdout or "").strip().splitlines() or ["no output"])[-1][:200])
    try:
        d = json.loads(r.stdout)
    except ValueError:
        raise ConnectorError("deja stats did not return JSON (deja-vu 0.25 or newer is needed)") from None
    if (not isinstance(d, dict) or not isinstance(d.get("harnesses"), list) or not isinstance(d.get("top_projects") or [], list)
            or not isinstance(d.get("recall") or {}, dict)):
        raise ConnectorError("unexpected deja stats output (deja-vu 0.25 or newer is needed)")
    return d


@register
class Deja(Connector):
    type_id = "deja"
    title = "AI agents on this computer (via deja-vu, if installed)"
    auth = "none"

    def metrics(self, conn):
        return [
            {"name": "agents.sessions", "unit": "sessions", "kind": "gauge", "description": "AI agent sessions in the window, all agents"},
            {"name": "agents.messages", "unit": "messages", "kind": "gauge", "description": "messages in those sessions"},
            {"name": "agents.sessions_by_agent", "unit": "sessions", "kind": "gauge", "description": "sessions per agent (Claude, Codex, Cursor, ...)"},
            {"name": "agents.messages_by_agent", "unit": "messages", "kind": "gauge", "description": "messages per agent"},
            {"name": "agents.sessions_by_project", "unit": "sessions", "kind": "gauge", "description": "sessions per project folder (top projects deja reports)"},
            {"name": "agents.memory_recalls", "unit": "recalls", "kind": "gauge", "description": "times deja's memory was recalled into an agent"},
        ]

    def default_metrics(self):
        return [m["name"] for m in self.metrics({})]

    def validate(self, params):
        w = params.setdefault("window", "30d")
        if w not in _WINDOWS:
            raise ConnectorError("window must be one of " + ", ".join(sorted(_WINDOWS)))

    def collect(self, conn, selected, ctx):
        w = (conn.get("params") or {}).get("window", "30d")
        d = run_stats(w, ctx.get("runner"))
        cid, out = conn["id"], []

        def add(m, v, unit, dims=None):
            if m in selected and isinstance(v, (int, float)) and not isinstance(v, bool):
                out.append(make_sample(cid, "deja", m, v, unit, "gauge", {"window": w, **(dims or {})}))
        add("agents.sessions", d.get("total_sessions"), "sessions")
        add("agents.messages", d.get("total_messages"), "messages")
        for h in d.get("harnesses") or []:
            if isinstance(h, dict) and h.get("harness"):
                add("agents.sessions_by_agent", h.get("sessions"), "sessions", {"agent": str(h["harness"])})
                add("agents.messages_by_agent", h.get("messages"), "messages", {"agent": str(h["harness"])})
        for p in d.get("top_projects") or []:
            if isinstance(p, dict) and p.get("project"):
                add("agents.sessions_by_project", p.get("sessions"), "sessions", {"project": str(p["project"])[-60:]})
        add("agents.memory_recalls", (d.get("recall") or {}).get("recalls_served"), "recalls")
        if not out:
            raise ConnectorError("deja reported no numbers for the selected metrics")
        return out
