"""The people directory: policies/people.yaml (public, fictional) merged with policies/people.local.yaml (untracked).

The repo is public, so real people (testers' addresses for bridge invites, on-call) go in `people.local.yaml`,
which .gitignore keeps out of git. Its entries are merged over the public ones by email (a local entry with the
same email replaces the public one; new emails are added). A `meeting_domain` in the local file wins too.
Logged as counts only, never addresses.
"""

from __future__ import annotations

import logging
from pathlib import Path

import yaml

log = logging.getLogger(__name__)
LOCAL_NAME = "people.local.yaml"


def configured_local_file() -> Path | None:
    """settings.people_local_file (GKE: the mounted secret), or None for the sibling of people.yaml."""
    from .config import settings  # late: config imports nothing from here, but keep the module import-light

    return settings().people_local_file


def load_people(path: Path, *, include_local: bool = True, local_path: Path | None = None) -> dict:
    """{"people": [...], "meeting_domain": ...} from `path` (people.yaml) and the local file: `local_path`, else
    settings.people_local_file, else people.local.yaml next to `path`."""
    path = Path(path)
    data = yaml.safe_load(path.read_text()) or {}
    people = list(data.get("people") or [])
    if include_local:
        local_path = Path(local_path or configured_local_file() or path.with_name(LOCAL_NAME))
    if include_local and local_path and local_path.is_file():
        local = yaml.safe_load(local_path.read_text()) or {}
        extra = list(local.get("people") or [])
        mine = {str(p.get("email", "")).lower() for p in extra}
        people = [p for p in people if str(p.get("email", "")).lower() not in mine] + extra
        if local.get("meeting_domain"):
            data["meeting_domain"] = local["meeting_domain"]
        log.info("people directory: local entries merged", extra={"local": len(extra), "people": len(people)})
    return {"people": people, "meeting_domain": data.get("meeting_domain")}
