from datetime import timedelta

import pytest
from miva_config import settings
from miva_voice.core.bus import EventBus
from miva_voice.core.clock import FakeClock
from miva_voice.diarization.directory import PeopleDirectory


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def bus():
    return EventBus()


@pytest.fixture
def directory():
    return PeopleDirectory.from_file(settings().policy_dir / "people.yaml")


@pytest.fixture
def at(clock):
    """at(1.5) -> datetime 1.5 s after the fake clock's start."""
    t0 = clock.now()
    return lambda s: t0 + timedelta(seconds=s)
