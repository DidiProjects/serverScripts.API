"""Free periods (roadmap 4.1): reservations, running jobs, slack, project lock, 30-minute slots."""

from datetime import UTC, datetime, timedelta

import pytest

from app.domain.availability import Asap, Hold, Platform, Request, Window, align_up, asap, windows

H = timedelta(hours=1)
NOW = datetime(2026, 12, 1, 9, 10, tzinfo=UTC)
DAY_END = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
PLATFORM = Platform(
    node_cpus=16,
    reserve_slack_cpus=4,
    asap_slack_cpus=2,
    slot=timedelta(minutes=30),
    lead_min=timedelta(minutes=30),
    lead_max=timedelta(days=14),
)


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 1, hour, minute, tzinfo=UTC)


def ask(cpus: int, hours: float, start: datetime = NOW, end: datetime = DAY_END) -> Request:
    return Request(cpus=cpus, duration=timedelta(hours=hours), window_start=start, window_end=end)


def reservation(start, end, cpus):
    return Hold(start, end, cpus, "reservation")


def job(start, end, cpus):
    return Hold(start, end, cpus, "job")


@pytest.mark.parametrize(
    ("moment", "expected"),
    [(at(9, 10), at(9, 30)), (at(9, 30), at(9, 30)), (at(9, 31), at(10, 0)), (at(23, 59), at(0, 0) + 24 * H)],
)
def test_slots_are_aligned_to_30_minutes(moment, expected):
    assert align_up(moment, PLATFORM.slot) == expected


CASES = [
    # (name, request, holds, locks, expected windows)
    (
        "empty node: every start from the lead time to the end of the window",
        ask(4, 2),
        [],
        [],
        [Window(at(10), at(18, 30))],
    ),
    (
        "slack: 16 cores minus 4 always free leaves 12; 13 never fits",
        ask(13, 1),
        [],
        [],
        [],
    ),
    (
        "a reservation of 10 cores from 12h to 14h blocks starts whose session crosses it",
        ask(4, 2),
        [reservation(at(12), at(14), 10)],
        [],
        [Window(at(10), at(10, 30)), Window(at(14), at(18, 30))],
    ),
    (
        "a running job holds its cores until its end",
        ask(8, 1),
        [job(at(8), at(13), 6)],
        [],
        [Window(at(13), at(18, 30))],
    ),
    (
        "holds that do not overlap in time do not add up",
        ask(6, 1),
        [reservation(at(10), at(11), 6), reservation(at(11), at(12), 6)],
        [],
        [Window(at(10), at(18, 30))],
    ),
    (
        "holds that overlap add up only where they overlap",
        ask(6, 1),
        [reservation(at(10), at(12), 4), reservation(at(11), at(13), 4)],
        [],
        [Window(at(10), at(10, 30)), Window(at(12), at(18, 30))],
    ),
    (
        "the project's own session locks its period, whatever the cores",
        ask(2, 2),
        [],
        [(at(13), at(15))],
        [Window(at(10), at(11, 30)), Window(at(15), at(18, 30))],
    ),
    (
        "nothing before the minimum lead time",
        ask(2, 1, start=at(9, 10), end=at(10, 30)),
        [],
        [],
        [Window(at(10), at(11))],
    ),
]


@pytest.mark.parametrize(("name", "request_", "holds", "locks", "expected"), CASES, ids=[c[0] for c in CASES])
def test_windows(name, request_, holds, locks, expected):
    assert windows(request_, PLATFORM, holds, locks, NOW) == expected


def test_nothing_beyond_the_maximum_lead_time():
    platform = Platform(16, 4, 2, timedelta(minutes=30), timedelta(minutes=30), timedelta(hours=2))
    assert windows(ask(2, 1), platform, [], [], NOW) == [Window(at(10), at(11, 30))]


@pytest.mark.parametrize(
    ("name", "request_", "holds", "locks", "expected"),
    [
        ("free now", ask(4, 2), [], [], Asap(NOW, "free")),
        (
            "a reservation in the way: the first slot after it",
            ask(8, 2),
            [reservation(at(10), at(12), 10)],
            [],
            Asap(at(12), "reservation"),
        ),
        (
            "running jobs in the way: when they end",
            ask(8, 1),
            [job(at(8), at(11), 10)],
            [],
            Asap(at(11), "busy"),
        ),
        ("the project's session in the way", ask(2, 1), [], [(at(9), at(10))], Asap(at(10), "locked")),
        ("never within the window", ask(15, 1), [], [], Asap(None, "busy")),
    ],
)
def test_asap(name, request_, holds, locks, expected):
    assert asap(request_, PLATFORM, holds, locks, NOW) == expected
