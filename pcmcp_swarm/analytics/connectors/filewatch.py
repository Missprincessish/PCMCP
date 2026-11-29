"""Local folder watcher (read-only metadata). One entity per file: relative path -> {size, mtime}.

Reads names, sizes and modified times inside ONE folder the owner chose. It never opens file contents and
never leaves the folder. A listing is complete, so a file that disappears from a successful listing is a
removal; if the folder cannot be read the source is 'inaccessible' and nothing is marked deleted.
Polling is the portable base. Native event watchers per OS are a later adapter on the same interface.
"""
from __future__ import annotations

import os

from . import Connector, ConnectorError, register
from ..core import observation

MAX_FILES = 20000


@register
class FileWatch(Connector):
    type_id = "files"
    title = "Folder watcher (names, sizes, times only)"
    auth = "none"
    kind = "state"          # returns observations, not numeric samples

    def metrics(self, conn):
        return [{"name": "files.entries", "unit": "", "kind": "state", "description": "file created/modified/renamed(as removed+added)/removed"}]

    def validate(self, params):
        p = params.get("folder")
        if not p or not os.path.isdir(os.path.expanduser(p)):
            raise ConnectorError("params.folder must be an existing folder")

    def observe(self, conn, ctx):
        root = os.path.realpath(os.path.expanduser(conn["params"]["folder"]))
        if not os.path.isdir(root):
            raise ConnectorError("folder is not accessible")
        out = []
        for dp, dn, fn in os.walk(root, followlinks=False):
            for f in fn:
                p = os.path.join(dp, f)
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if len(out) >= MAX_FILES:
                    raise ConnectorError(f"more than {MAX_FILES} files: pick a smaller folder")
                out.append(observation(os.path.relpath(p, root), {"size": st.st_size, "mtime_ns": st.st_mtime_ns}, entity_type="file"))
        return out, True
