"""Inactivity (docs/ARQUITETURA.md, section 8.3). Pure: the worker loads the hub's last activity and
the job's CPU samples first.

A minute is idle when no browser touched the IDE for over a minute and the job used less than
`cpu_threshold` of one core since the previous sample. Without two samples (the agent has not
written yet, or stopped) the minute is unknown and the count stays: a missing sample never ends
a session. Any active minute resets the count.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

BROWSER_GRACE = timedelta(minutes=1)


@dataclass(frozen=True)
class Sample:
    """The job's CPU time so far, in seconds, measured at `at`."""

    cpu_seconds: float
    at: datetime


@dataclass(frozen=True)
class Rules:
    warn_minutes: int
    end_minutes: int
    cpu_threshold: float  # fraction of one core


@dataclass(frozen=True)
class Step:
    minutes: int
    action: Literal["warn", "end", "clear"] | None


def idle_minute(
    last_activity: datetime | None,
    now: datetime,
    previous: Sample | None,
    current: Sample | None,
    threshold: float,
) -> bool | None:
    if last_activity is not None and now - last_activity <= BROWSER_GRACE:
        return False
    if previous is None or current is None or current.at <= previous.at:
        return None
    used = (current.cpu_seconds - previous.cpu_seconds) / (current.at - previous.at).total_seconds()
    return used < threshold


def step(minutes: int, warned: bool, idle: bool | None, rules: Rules) -> Step:
    if idle is None:
        return Step(minutes, None)
    if not idle:
        return Step(0, "clear" if warned else None)
    minutes += 1
    if minutes >= rules.end_minutes:
        return Step(minutes, "end")
    if minutes >= rules.warn_minutes and not warned:
        return Step(minutes, "warn")
    return Step(minutes, None)
