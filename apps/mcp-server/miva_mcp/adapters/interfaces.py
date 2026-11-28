"""Adapter Protocols. `simulator.py` implements them against the broadcast simulator."""

from typing import Protocol


class PlayoutSystem(Protocol):
    async def get_schedule(self, channel: str) -> dict: ...


class AssetStore(Protocol):
    async def get_asset_status(self, channel: str, program_id: str) -> dict: ...
    async def copy_asset(self, channel: str, program_id: str, from_side: str, to_side: str) -> dict: ...
    async def verify_asset_qc(self, channel: str, program_id: str, side: str) -> dict: ...


class SourceFeeds(Protocol):
    async def get_source_feed_health(self, channel: str) -> dict: ...


class MonitoringProbes(Protocol):
    async def get_probe_health(self, channel: str) -> dict: ...


class Pager(Protocol):
    async def page_team(self, team: str, incident_id: str, summary: str) -> dict: ...


class MeetBridge(Protocol):
    async def create_meet_bridge(self, incident_id: str) -> dict: ...
