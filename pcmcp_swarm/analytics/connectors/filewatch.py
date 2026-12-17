"""Local folder watcher (read-only metadata). One entity per file: relative path -> {size, mtime}.

Reads names, sizes and modified times inside ONE folder the owner chose. It never opens file contents and
never leaves the folder. A listing is complete, so a file that disappears from a successful listing is a
removal; if the folder cannot be read the source is 'inaccessible' and nothing is marked deleted.

1.5.0: every read also stores three totals as numbers (file count, total size, files changed in the last 24 hours),
so big folders work too: past MAX_FILES files, per-file change tracking pauses for that folder (it says so) and the
totals keep being counted. Paths may be typed with ~, quotes, spaces, a trailing slash, Terminal drag-and-drop escapes
(\\ ) or a file:// URL. When a read fails, the real reason is given (missing, not a folder, permission denied).
"""
from __future__ import annotations

import errno
import os
import re
import sys
import time
import urllib.request
from urllib.parse import urlparse

from . import Connector, ConnectorError, make_sample, register
from ..core import observation

MAX_FILES = 20000          # per-file change tracking limit (state table size)
MAX_COUNT = 2_000_000      # totals walk stops here (says so)
MAX_SECONDS = 60
_PROJECT = re.compile(r"^[^\x00-\x1f]{1,40}$")
M_COUNT, M_BYTES, M_RECENT = "files.count", "files.total_bytes", "files.changed_24h"


def normalize_folder(raw) -> str:
    """'~/My Folder/', '"/Users/me/My Folder"', '/Users/me/My\\ Folder', 'file:///Users/me/My%20Folder' -> absolute path."""
    s = str(raw or "").strip()
    # quotes around the path, straight or "smart" (macOS often turns a typed ' into ‘ or ’), in any mix
    s = s.strip().strip("'\"“”‘’`").strip()
    if s.lower().startswith("file://"):
        parsed = urlparse(s)
        raw_path = f"//{parsed.netloc}{parsed.path}" if parsed.netloc and parsed.netloc.lower() != "localhost" else parsed.path
        s = urllib.request.url2pathname(raw_path)
    if "\\" in s and os.sep == "/":
        s = re.sub(r"\\(.)", r"\1", s)          # Terminal drag-and-drop escapes: My\ Folder -> My Folder
    s = os.path.expanduser(s)                   # ~ only: no $VAR expansion (could echo environment values back)
    return os.path.abspath(s) if s else ""


def _why(path: str, e: OSError | None = None) -> str:
    """The real reason a folder can't be read, in plain words."""
    if e is None:
        try:
            st = os.stat(path)
        except OSError as x:
            e = x
        else:
            import stat as _st
            if not _st.S_ISDIR(st.st_mode):
                return f"{path} is a file, not a folder. Pick the folder that contains it."
            try:
                os.listdir(path)
                return ""
            except OSError as x:
                e = x
    if e.errno == errno.ENOENT:
        parent = os.path.dirname(path)
        near = ""
        try:
            want = os.path.basename(path).lower()
            for n in os.listdir(parent):
                if n.lower() == want:
                    near = f" Did you mean {os.path.join(parent, n)}? (letters must match exactly)"
                    break
        except OSError:
            pass
        return f"{path} does not exist.{near}"
    if e.errno == errno.ENOTDIR:
        return f"{path} is not a folder (part of the path is a file)."
    if e.errno == errno.EPERM and sys.platform == "darwin":
        return (f"macOS is blocking access to {path} (Operation not permitted). Open System Settings > Privacy & Security >"
                " Files and Folders (or Full Disk Access) and allow PCMCP (or Terminal, if you started it from Terminal), then press Read now.")
    if e.errno in (errno.EACCES, errno.EPERM):
        return (f"Permission denied for {path}: your user account is not allowed to open this folder."
                " In Finder use Get Info > Sharing & Permissions to give yourself Read access, or pick another folder.")
    return f"{path} could not be read: {e.strerror or e}"


@register
class FileWatch(Connector):
    type_id = "files"
    title = "Folder watcher (names, sizes, times only)"
    auth = "none"
    kind = "state"          # returns observations (per-file changes) and also stores totals as numbers

    def metrics(self, conn):
        return [
            {"name": "files.entries", "unit": "", "kind": "state", "description": "file created/modified/renamed(as removed+added)/removed"},
            {"name": M_COUNT, "unit": "files", "kind": "gauge", "description": "number of files in the folder (all subfolders)"},
            {"name": M_BYTES, "unit": "bytes", "kind": "gauge", "description": "total size of those files"},
            {"name": M_RECENT, "unit": "files", "kind": "gauge", "description": "files created or changed in the last 24 hours"},
        ]

    def default_metrics(self):
        return ["files.entries", M_COUNT, M_BYTES, M_RECENT]

    def validate(self, params):
        p = normalize_folder(params.get("folder"))
        if not p:
            raise ConnectorError("Folder is empty. Type or paste the folder's path, for example ~/Documents/My Project")
        why = _why(p)
        if why:
            raise ConnectorError(why)
        params["folder"] = p                    # store the cleaned absolute path
        proj = params.get("project")
        if proj is not None:
            proj = str(proj).strip()
            if not _PROJECT.match(proj):
                raise ConnectorError("Project tab name must be 1 to 40 characters")
            params["project"] = proj

    def observe(self, conn, ctx):
        root = os.path.realpath(normalize_folder(conn["params"]["folder"]))
        why = _why(root)
        if why:
            raise ConnectorError(why)
        out, errors = [], []
        count = total = recent = 0
        cutoff = time.time() - 86400
        started = time.monotonic()
        tracking = True
        stopped = ""

        def onerror(e):
            if e.filename and os.path.realpath(e.filename) == root:
                raise ConnectorError(_why(root, e))
            errors.append(e)

        for dp, dn, fn in os.walk(root, followlinks=False, onerror=onerror):
            for f in fn:
                p = os.path.join(dp, f)
                try:
                    st = os.lstat(p)
                except FileNotFoundError:
                    continue                 # deleted while we looked: not an error
                except OSError as e:
                    errors.append(e)
                    continue
                count += 1
                total += st.st_size
                if st.st_mtime >= cutoff:
                    recent += 1
                if tracking:
                    if len(out) >= MAX_FILES:
                        tracking, out = False, []
                    else:
                        out.append(observation(os.path.relpath(p, root), {"size": st.st_size, "mtime_ns": st.st_mtime_ns}, entity_type="file"))
            if count >= MAX_COUNT or time.monotonic() - started > MAX_SECONDS:
                stopped = f"stopped counting after {count:,} files / {MAX_SECONDS} s: totals are a lower bound"
                break
        cid = conn["id"]
        # totals are always stored (folders added before 1.5.0 have no totals in their metric list and must still get them)
        ctx.setdefault("samples", []).extend(make_sample(cid, "files", m, v, u, "gauge") for m, v, u in
                                             ((M_COUNT, count, "files"), (M_BYTES, total, "bytes"), (M_RECENT, recent, "files")))
        warn = ctx.setdefault("warnings", [])
        if not tracking:
            warn.append(f"more than {MAX_FILES:,} files, so per-file change tracking is off for this folder; totals are still counted")
        if stopped:
            warn.append(stopped)
        if errors:
            first = errors[0]
            warn.append(f"{len(errors)} item(s) inside could not be read, first: {_why(first.filename or root, first)}")
        complete = tracking and not errors and not stopped
        return out, complete
