"""The session's state machine (docs/ARQUITETURA.md, section 5). The only place transitions are
decided: services and the worker call next_state and persist what it returns. Pure: no I/O, no
clock, no framework.
"""

from dataclasses import dataclass
from enum import StrEnum


class State(StrEnum):
    SCHEDULED = "scheduled"
    PREPARING = "preparing"
    QUEUED = "queued"
    STARTING = "starting"
    READY = "ready"
    ENDING = "ending"
    ENDED = "ended"
    CANCELLED = "cancelled"


class Event(StrEnum):
    PREP_DUE = "prep_due"  # a scheduled session is 30 min away (or an asap one was asked for)
    PREP_DONE = "prep_done"  # the preparation ended, with or without failed packages
    SUBMITTED = "submitted"  # asap without packages to prepare: straight to the queue
    ALLOCATED = "allocated"  # Slurm started the session's job
    HUB_READY = "hub_ready"  # the IDE answered through the hub
    FAILED = "failed"  # the job or the IDE failed before or while starting
    CANCEL = "cancel"  # the person gave up before it started
    END = "end"  # time limit, the person, inactivity, the admin or the project closing
    JOB_GONE = "job_gone"  # the job left Slurm


class EndReason(StrEnum):
    TIME_LIMIT = "time_limit"
    USER = "user"
    IDLE = "idle"
    ADMIN = "admin"
    FAILED = "failed"
    PROJECT_CLOSED = "project_closed"


TERMINAL = frozenset({State.ENDED, State.CANCELLED})
# States that hold the project's lock (the exclusion constraint's WHERE): every state but these.
LIVE = frozenset(State) - TERMINAL

_TRANSITIONS: dict[tuple[State, Event], State] = {
    (State.SCHEDULED, Event.PREP_DUE): State.PREPARING,
    (State.SCHEDULED, Event.CANCEL): State.CANCELLED,
    (State.PREPARING, Event.PREP_DONE): State.QUEUED,
    (State.PREPARING, Event.CANCEL): State.CANCELLED,
    (State.PREPARING, Event.FAILED): State.ENDED,
    (State.QUEUED, Event.ALLOCATED): State.STARTING,
    (State.QUEUED, Event.CANCEL): State.CANCELLED,
    (State.QUEUED, Event.FAILED): State.ENDED,
    (State.STARTING, Event.HUB_READY): State.READY,
    (State.STARTING, Event.CANCEL): State.CANCELLED,
    (State.STARTING, Event.FAILED): State.ENDED,
    (State.STARTING, Event.END): State.ENDING,
    (State.READY, Event.END): State.ENDING,
    (State.READY, Event.FAILED): State.ENDED,
    (State.READY, Event.JOB_GONE): State.ENDED,
    (State.ENDING, Event.JOB_GONE): State.ENDED,
    # A job may leave Slurm (time limit, node lost) before the API saw it ready.
    (State.STARTING, Event.JOB_GONE): State.ENDED,
    (State.QUEUED, Event.JOB_GONE): State.ENDED,
}

# Where a new session starts: scheduled with a reservation, or asap (preparing first, or queued
# when there is nothing to prepare).
INITIAL = frozenset({State.SCHEDULED, State.PREPARING, State.QUEUED})


class InvalidTransition(ValueError):
    def __init__(self, state: State, event: Event) -> None:
        super().__init__(f"no transition from {state} on {event}")
        self.state = state
        self.event = event


@dataclass(frozen=True)
class Transition:
    state: State
    end_reason: EndReason | None = None


def next_state(state: State, event: Event, reason: EndReason | None = None) -> Transition:
    """The state after `event`, and the end reason when the session ends.

    A session that fails ends as failed; one whose job leaves Slurm while ready ends by its time
    limit unless a reason was given (the job's end event says which); END carries the reason
    that was asked for (the person, inactivity, the admin, the project closing, the time limit)
    and holds it until the job is gone.
    """
    target = _TRANSITIONS.get((state, event))
    if target is None:
        raise InvalidTransition(state, event)
    if target is State.ENDED:
        if event is Event.FAILED:
            return Transition(target, EndReason.FAILED)
        return Transition(target, reason or EndReason.TIME_LIMIT)
    if target is State.ENDING:
        if reason is None:
            raise ValueError("ending a session needs a reason")
        return Transition(target, reason)
    return Transition(target)
