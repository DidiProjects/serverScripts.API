"""Free periods for a session (docs/ARQUITETURA.md, section 8.1). Pure: the caller loads Slurm's and
the database's picture first, so the rules are tested with tables of cases.

The search window is cut into slots (30 min). A slot's free cores are the node's cores minus what
holds them then (Slurm reservations, which include other scheduled sessions and services, and
running or starting jobs until their end) minus the slack kept free. A start is possible when every
slot of the session has the cores and the project is not locked (another of its sessions) in any.
Memory does not enter: it comes with the cores (decision 12.22).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True)
class Hold:
    """Cores taken from `start` to `end`."""

    start: datetime
    end: datetime
    cpus: int
    kind: str  # "reservation" or "job"


@dataclass(frozen=True)
class Window:
    """Possible starts: from `start` to `end`, exclusive, in slot steps."""

    start: datetime
    end: datetime


@dataclass(frozen=True)
class Asap:
    expected_start: datetime | None  # None: not within the searched window
    reason: str  # "free", "reservation", "busy" or "locked"


@dataclass(frozen=True)
class Request:
    cpus: int
    duration: timedelta
    window_start: datetime
    window_end: datetime


@dataclass(frozen=True)
class Platform:
    node_cpus: int
    reserve_slack_cpus: int  # always left free for scheduling
    asap_slack_cpus: int  # what "as soon as possible" must leave free
    slot: timedelta
    lead_min: timedelta
    lead_max: timedelta


def align_up(moment: datetime, slot: timedelta) -> datetime:
    """The first slot boundary at or after `moment` (boundaries counted from the Unix epoch)."""
    epoch = datetime(1970, 1, 1, tzinfo=moment.tzinfo)
    steps = -(-(moment - epoch) // slot)
    return epoch + steps * slot


def _used(holds: list[Hold], start: datetime, end: datetime) -> tuple[int, set[str]]:
    """The most cores held at any instant of [start, end), and the kinds holding them."""
    overlapping = [h for h in holds if h.start < end and h.end > start]
    points = sorted({start, *(h.start for h in overlapping if h.start > start)})
    peak, kinds = 0, set()
    for point in points:
        active = [h for h in overlapping if h.start <= point < h.end]
        total = sum(h.cpus for h in active)
        if total > peak:
            peak, kinds = total, {h.kind for h in active}
    return peak, kinds


def _locked(locks: list[tuple[datetime, datetime]], start: datetime, end: datetime) -> bool:
    return any(lock_start < end and lock_end > start for lock_start, lock_end in locks)


def _fits(
    platform: Platform, holds: list[Hold], cpus: int, slack: int, start: datetime, end: datetime
) -> bool:
    used, _ = _used(holds, start, end)
    return platform.node_cpus - used - slack >= cpus


def windows(
    request: Request,
    platform: Platform,
    holds: list[Hold],
    locks: list[tuple[datetime, datetime]],
    now: datetime,
) -> list[Window]:
    """The ranges of possible scheduled starts within the request's window."""
    first = align_up(max(request.window_start, now + platform.lead_min), platform.slot)
    last = min(request.window_end, now + platform.lead_max)
    result: list[Window] = []
    start = first
    while start <= last:
        end = start + request.duration
        ok = not _locked(locks, start, end) and _fits(
            platform, holds, request.cpus, platform.reserve_slack_cpus, start, end
        )
        if ok:
            if result and result[-1].end == start:
                result[-1] = Window(result[-1].start, start + platform.slot)
            else:
                result.append(Window(start, start + platform.slot))
        start += platform.slot
    return result


def asap(
    request: Request,
    platform: Platform,
    holds: list[Hold],
    locks: list[tuple[datetime, datetime]],
    now: datetime,
) -> Asap:
    """When "as soon as possible" would start: now if the cores are free for the whole duration,
    else the first slot boundary that has them, with what is in the way now."""
    end = now + request.duration
    if _locked(locks, now, end):
        reason = "locked"
    elif _fits(platform, holds, request.cpus, platform.asap_slack_cpus, now, end):
        return Asap(now, "free")
    else:
        _, kinds = _used(holds, now, end)
        reason = "reservation" if "reservation" in kinds else "busy"
    start = align_up(now, platform.slot)
    while start <= request.window_end:
        stop = start + request.duration
        if not _locked(locks, start, stop) and _fits(
            platform, holds, request.cpus, platform.asap_slack_cpus, start, stop
        ):
            return Asap(start, reason)
        start += platform.slot
    return Asap(None, reason)


def free_through(node_cpus: int, holds: list[Hold], cpus: int, start: datetime, end: datetime) -> bool:
    """Whether `cpus` cores stay free all through [start, end), with no slack: what more time for a
    session already running needs (its cores are taken; only what others hold then can stop it)."""
    used, _ = _used(holds, start, end)
    return node_cpus - used >= cpus
