"""Admin settings (roadmap 6.2): each value's shape, the checks across keys, the AI window."""

from datetime import UTC, datetime, timedelta

import pytest

from app.domain.settings import InvalidSetting, merged
from app.services.availability import window_holds

STORED = {
    "session.cpus": {"min": 1, "max": 8, "default": 2},
    "idle.warn_minutes": 20,
    "idle.end_minutes": 30,
    "retention.days": 30,
    "retention.warn_days": 7,
    "schedule.lead_minutes": {"min": 30, "max": 20160},
    "schedule.slot_minutes": 30,
    "server.paused": False,
}


def test_a_valid_change_is_kept_whole():
    result = merged(STORED, {"session.cpus": {"min": 1, "max": 12, "default": 4}, "idle.end_minutes": 45})
    assert result["session.cpus"] == {"min": 1, "max": 12, "default": 4}
    assert result["idle.end_minutes"] == 45
    window = merged(STORED, {"llm.window": {"start": "01:30", "hours": 6, "cpus": 8}})["llm.window"]
    assert window == {"start": "01:30", "hours": 6, "cpus": 8}
    assert merged(STORED, {"llm.window": None})["llm.window"] is None


@pytest.mark.parametrize(
    ("changes", "key"),
    [
        ({"session.cpus": {"min": 4, "max": 2, "default": 3}}, "session.cpus"),
        ({"session.cpus": {"min": 1, "max": 8, "default": 9}}, "session.cpus"),
        ({"session.cpus": {"min": 1, "max": 8}}, "session.cpus"),
        ({"session.cpus": {"min": "1", "max": 8, "default": 2}}, "session.cpus"),
        ({"idle.warn_minutes": 40}, "idle.warn_minutes"),
        ({"idle.cpu_threshold": 2}, "idle.cpu_threshold"),
        ({"idle.end_minutes": True}, "idle.end_minutes"),
        ({"retention.warn_days": 30}, "retention.warn_days"),
        ({"schedule.slot_minutes": 60}, "schedule.lead_minutes"),
        ({"llm.window": {"start": "25:00", "hours": 6, "cpus": 8}}, "llm.window"),
        ({"server.paused": True}, "server.paused"),
        ({"session.memory_mb_per_cpu": 4096}, "session.memory_mb_per_cpu"),
    ],
)
def test_a_wrong_change_names_its_key(changes, key):
    with pytest.raises(InvalidSetting) as error:
        merged(STORED, changes)
    assert key in error.value.fields


def test_the_ai_window_holds_cores_every_day():
    now = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)
    holds = window_holds({"start": "01:00", "hours": 6, "cpus": 8}, now, now + timedelta(days=3))
    assert [(h.start.day, h.start.hour, h.end.hour, h.cpus) for h in holds] == [
        (1, 1, 7, 8),  # the one in progress
        (2, 1, 7, 8),
        (3, 1, 7, 8),
        (4, 1, 7, 8),  # starts before the end of the search
    ]
    assert window_holds(None, now, now + timedelta(days=3)) == []
