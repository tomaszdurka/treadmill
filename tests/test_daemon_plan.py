import pytest

from treadmill.daemon import Action, plan
from treadmill.device import State


@pytest.mark.parametrize(
    ("target", "state", "speed", "expected"),
    [
        # want stopped
        (None, State.RUNNING, 3.0, Action.STOP),
        (None, State.PAUSED, 0.0, Action.STOP),
        (None, State.STARTING, 0.0, Action.STOP),
        (None, State.STOPPING, 1.0, Action.DONE),
        (None, State.IDLE, 0.0, Action.DONE),
        (None, State.UNKNOWN, None, Action.WAIT),
        # want a speed
        (3.0, State.IDLE, 0.0, Action.START),
        (3.0, State.STOPPING, 0.5, Action.START),
        (3.0, State.PAUSED, 0.0, Action.START),
        (3.0, State.STARTING, 0.0, Action.WAIT),
        (3.0, State.UNKNOWN, None, Action.WAIT),
        (3.0, State.RUNNING, 0.5, Action.SET_SPEED),
        (3.0, State.RUNNING, None, Action.SET_SPEED),
        (3.0, State.RUNNING, 3.0, Action.DONE),
        (3.0, State.RUNNING, 3.004, Action.DONE),
    ],
)
def test_plan(target, state, speed, expected):
    assert plan(target, state, speed) is expected


@pytest.mark.parametrize("state", [State.IDLE, State.STOPPING, State.PAUSED])
def test_speed_intent_that_may_not_start_is_abandoned_on_stopped_belt(state):
    assert plan(3.0, state, 0.0, may_start=False) is Action.ABANDON


def test_speed_intent_that_may_not_start_still_applies_when_running():
    assert plan(3.0, State.RUNNING, 2.0, may_start=False) is Action.SET_SPEED
