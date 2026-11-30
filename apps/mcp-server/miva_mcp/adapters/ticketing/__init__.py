"""Ticket systems behind the `Ticketing` port: simulated (local store), Jira Cloud, ServiceNow.

`build_ticketing(cfg)` is called only by the composition root (main.py), which picks one from
`ticketing.system` in config.py.
"""

from __future__ import annotations

from miva_config import Settings

from ..interfaces import Ticketing
from .jira import JiraTicketing
from .servicenow import ServiceNowTicketing
from .simulated import SimulatedTicketing


def build_ticketing(cfg: Settings) -> Ticketing:
    kind = cfg.ticketing.system
    if kind == "jira":
        return JiraTicketing(cfg)
    if kind == "servicenow":
        return ServiceNowTicketing(cfg)
    return SimulatedTicketing(cfg.ticketing.simulated_path)


__all__ = ["JiraTicketing", "ServiceNowTicketing", "SimulatedTicketing", "build_ticketing"]
