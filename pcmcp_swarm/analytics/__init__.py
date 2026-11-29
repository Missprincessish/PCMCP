"""PCMCP analytics: one shared metric format, a local store, and connectors that feed it.

Local-first and read-only. Nothing here sends data anywhere unless the owner adds a connection
that reads from a service, and then only the read calls that connector documents.
"""
from __future__ import annotations

SCHEMA = "pcmcp.metric"
SCHEMA_VERSION = 1
