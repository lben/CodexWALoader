import pytest

from waloader.domain import (
    InvalidStateTransition,
    RuntimeState,
    transition_runtime,
)


def test_runtime_happy_path() -> None:
    state = RuntimeState.CREATED
    for target in (
        RuntimeState.STAGING,
        RuntimeState.INSTALLING,
        RuntimeState.TESTING,
        RuntimeState.DEPLOYING,
        RuntimeState.RUNNING,
    ):
        state = transition_runtime(state, target)
    assert state is RuntimeState.RUNNING


def test_runtime_transition_is_idempotent_by_default() -> None:
    assert (
        transition_runtime(RuntimeState.RUNNING, RuntimeState.RUNNING)
        is RuntimeState.RUNNING
    )


def test_invalid_runtime_transition() -> None:
    with pytest.raises(InvalidStateTransition, match="cannot transition"):
        transition_runtime(RuntimeState.CREATED, RuntimeState.RUNNING)
