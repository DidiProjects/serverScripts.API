"""Inactivity rules (ARQUITETURA 8.3) and the activity agent's file."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from app.domain.idle import Rules, Sample, Step, idle_minute, step
from app.integrations.job_activity import JobActivityFiles, valid

NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
RULES = Rules(warn_minutes=20, end_minutes=30, cpu_threshold=0.05)


def sample(cpu, minutes_ago=0):
    return Sample(cpu, NOW - timedelta(minutes=minutes_ago))


@pytest.mark.parametrize(
    ("last_activity", "previous", "current", "expected"),
    [
        # A browser in the last minute: active, whatever the CPU.
        (NOW - timedelta(seconds=30), sample(0, 1), sample(0), False),
        # No browser, under 5% of a core (2.9 s in 60 s): idle.
        (None, sample(100, 1), sample(102.9), True),
        (NOW - timedelta(minutes=5), sample(100, 1), sample(102.9), True),
        # No browser, a script running (one core): active.
        (None, sample(100, 1), sample(160), False),
        # Exactly the threshold is not idle.
        (None, sample(100, 1), sample(103), False),
        # Unknown without two samples, or with a sample that did not move on.
        (None, None, sample(100), None),
        (None, sample(100, 1), None, None),
        (None, sample(100), sample(100), None),
    ],
)
def test_an_idle_minute(last_activity, previous, current, expected):
    assert idle_minute(last_activity, NOW, previous, current, RULES.cpu_threshold) is expected


@pytest.mark.parametrize(
    ("minutes", "warned", "idle", "expected"),
    [
        (0, False, True, Step(1, None)),
        (18, False, True, Step(19, None)),
        (19, False, True, Step(20, "warn")),
        (20, True, True, Step(21, None)),
        (28, True, True, Step(29, None)),
        (29, True, True, Step(30, "end")),
        (25, True, False, Step(0, "clear")),
        (5, False, False, Step(0, None)),
        (25, True, None, Step(25, None)),
    ],
)
def test_the_count(minutes, warned, idle, expected):
    assert step(minutes, warned, idle, RULES) == expected


def test_the_agent_file(tmp_path):
    files = JobActivityFiles(str(tmp_path))
    (tmp_path / "42.json").write_text(json.dumps({"cpu_seconds": 12.5, "at": NOW.timestamp()}))
    (tmp_path / "43.json").write_text('{"cpu_seconds": 1')
    assert files.read(42) == Sample(12.5, NOW)
    assert files.read(43) is None
    assert files.read(44) is None
    assert valid({"cpu_seconds": -1, "at": 1}) is None
    assert valid({"cpu_seconds": True, "at": 1}) is None
    assert valid([1, 2]) is None
