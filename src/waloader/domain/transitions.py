"""Validated runtime state transitions."""

from __future__ import annotations

from waloader.domain.models import RuntimeState

_TRANSITIONS: dict[RuntimeState, frozenset[RuntimeState]] = {
    RuntimeState.CREATED: frozenset(
        {RuntimeState.STAGING, RuntimeState.PENDING_DELETE}
    ),
    RuntimeState.STAGING: frozenset(
        {RuntimeState.INSTALLING, RuntimeState.DEPLOYMENT_FAILED}
    ),
    RuntimeState.INSTALLING: frozenset(
        {RuntimeState.TESTING, RuntimeState.DEPLOYMENT_FAILED}
    ),
    RuntimeState.TESTING: frozenset(
        {RuntimeState.DEPLOYING, RuntimeState.DEPLOYMENT_FAILED}
    ),
    RuntimeState.DEPLOYING: frozenset(
        {
            RuntimeState.RUNNING,
            RuntimeState.DEPLOYMENT_FAILED,
            RuntimeState.ROLLBACK_FAILED,
        }
    ),
    RuntimeState.RUNNING: frozenset(
        {
            RuntimeState.STOPPED,
            RuntimeState.FAILED,
            RuntimeState.STAGING,
            RuntimeState.PENDING_DELETE,
        }
    ),
    RuntimeState.STOPPED: frozenset(
        {
            RuntimeState.DEPLOYING,
            RuntimeState.STAGING,
            RuntimeState.PENDING_DELETE,
        }
    ),
    RuntimeState.DEPLOYMENT_FAILED: frozenset(
        {
            RuntimeState.STAGING,
            RuntimeState.RUNNING,
            RuntimeState.PENDING_DELETE,
        }
    ),
    RuntimeState.FAILED: frozenset(
        {
            RuntimeState.DEPLOYING,
            RuntimeState.STAGING,
            RuntimeState.STOPPED,
            RuntimeState.PENDING_DELETE,
        }
    ),
    RuntimeState.ROLLBACK_FAILED: frozenset(
        {RuntimeState.DEPLOYING, RuntimeState.STOPPED, RuntimeState.PENDING_DELETE}
    ),
    RuntimeState.PENDING_DELETE: frozenset(
        {RuntimeState.DELETED, RuntimeState.STOPPED}
    ),
    RuntimeState.DELETED: frozenset(),
}


class InvalidStateTransition(ValueError):
    """Raised when a runtime transition is not part of the state machine."""


def transition_runtime(
    current: RuntimeState,
    target: RuntimeState,
    *,
    allow_same: bool = True,
) -> RuntimeState:
    """Validate a state transition and return the target."""
    if current == target and allow_same:
        return target
    if target not in _TRANSITIONS[current]:
        raise InvalidStateTransition(f"cannot transition from {current} to {target}")
    return target
