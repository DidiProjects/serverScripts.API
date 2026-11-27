"""The session's state machine (docs/ARQUITETURA.md, section 5)."""

import pytest

from app.domain.session_state import (
    INITIAL,
    LIVE,
    TERMINAL,
    EndReason,
    Event,
    InvalidTransition,
    State,
    next_state,
)


def walk(state, *events):
    for event, reason in events:
        state = next_state(state, event, reason).state
    return state


def test_asap_path_to_ready_and_end():
    assert (
        walk(
            State.PREPARING,
            (Event.PREP_DONE, None),
            (Event.ALLOCATED, None),
            (Event.HUB_READY, None),
        )
        is State.READY
    )
    ending = next_state(State.READY, Event.END, EndReason.IDLE)
    assert (ending.state, ending.end_reason) == (State.ENDING, EndReason.IDLE)
    ended = next_state(State.ENDING, Event.JOB_GONE, EndReason.IDLE)
    assert (ended.state, ended.end_reason) == (State.ENDED, EndReason.IDLE)


def test_scheduled_prepares_before_its_time():
    assert next_state(State.SCHEDULED, Event.PREP_DUE).state is State.PREPARING


@pytest.mark.parametrize("state", [State.SCHEDULED, State.PREPARING, State.QUEUED, State.STARTING])
def test_cancel_before_ready(state):
    assert next_state(state, Event.CANCEL).state is State.CANCELLED


def test_ready_cannot_be_cancelled_only_ended():
    with pytest.raises(InvalidTransition):
        next_state(State.READY, Event.CANCEL)


def test_failures_end_as_failed():
    for state in (State.PREPARING, State.QUEUED, State.STARTING, State.READY):
        result = next_state(state, Event.FAILED)
        assert (result.state, result.end_reason) == (State.ENDED, EndReason.FAILED)


def test_job_gone_while_ready_is_the_time_limit_unless_told():
    assert next_state(State.READY, Event.JOB_GONE).end_reason is EndReason.TIME_LIMIT
    assert next_state(State.READY, Event.JOB_GONE, EndReason.ADMIN).end_reason is EndReason.ADMIN


def test_ending_needs_a_reason():
    with pytest.raises(ValueError, match="reason"):
        next_state(State.READY, Event.END)


@pytest.mark.parametrize("state", list(TERMINAL))
@pytest.mark.parametrize("event", list(Event))
def test_terminal_states_never_move(state, event):
    with pytest.raises(InvalidTransition):
        next_state(state, event, EndReason.USER)


def test_live_and_initial_sets():
    assert {State.SCHEDULED, State.PREPARING, State.QUEUED, State.STARTING, State.READY, State.ENDING} == LIVE
    assert INITIAL <= LIVE
