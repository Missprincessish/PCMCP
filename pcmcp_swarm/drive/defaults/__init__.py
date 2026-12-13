"""Packaged generic default templates for Google Drive swarm commands and read-only text tasks."""
from __future__ import annotations

import json
from importlib import resources


def load_default_json(filename: str) -> dict:
    """Load a packaged default JSON template from pcmcp_swarm.drive.defaults."""
    text = resources.files(__name__).joinpath(filename).read_text(encoding="utf-8")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"packaged default {filename} is not a JSON object")
    return data
