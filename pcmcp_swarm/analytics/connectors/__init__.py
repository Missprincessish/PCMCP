"""Connector interface and registry.

A connector knows how to (a) list the metrics it can provide for one connection and (b) read them.
It returns a list of samples built with schema.make_sample. It must not write anywhere outside the
analytics store and must read only what its docstring says.
"""
from __future__ import annotations

from ..schema import MetricError, make_sample  # noqa: F401  (re-export for connectors)


class ConnectorError(RuntimeError):
    pass


class Connector:
    type_id = ""
    title = ""
    default_host = ""        # the one host a stored key is ever sent to (shown to the owner when they enter it)
    auth = "none"            # none | token | api_key
    kind = "metric"          # metric: collect() returns numeric samples | state: observe() returns (observations, complete)
    available = True         # False = shape is registered but the live service is not implemented yet
    note = ""

    def metrics(self, conn: dict) -> list:
        """[{'name','unit','kind','description'}] the owner can choose from."""
        raise NotImplementedError

    def collect(self, conn: dict, selected: list, ctx: dict) -> list:
        """Return samples for the selected metric names. ctx: {'cfg','paths','secret'}."""
        raise NotImplementedError

    def observe(self, conn: dict, ctx: dict):
        """State connectors only: return (list of core.observation(...), complete: bool)."""
        raise NotImplementedError

    def validate(self, params: dict) -> None:
        """Raise ConnectorError for bad params when a connection is added."""


_REGISTRY: dict = {}


def register(cls):
    _REGISTRY[cls.type_id] = cls()
    return cls


def get(type_id: str) -> Connector:
    _load_all()
    if type_id not in _REGISTRY:
        raise ConnectorError(f"unknown connector type {type_id!r}; have: {', '.join(sorted(_REGISTRY))}")
    return _REGISTRY[type_id]


def all_types() -> list:
    _load_all()
    return [_REGISTRY[k] for k in sorted(_REGISTRY)]


def _load_all():
    from . import local, github, youtube, mcp_client, pypi, filewatch, posthog, cloudflare, deja, social, social2, csvimport  # noqa: F401
