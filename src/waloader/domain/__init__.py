"""Core domain types and state transitions."""

from waloader.domain.models import (
    AppRecord,
    ArchiveConflict,
    ArchiveImportMode,
    ArchiveImportPlan,
    ArchivePurpose,
    ArchiveScope,
    ArchiveSelection,
    DesiredState,
    Role,
    RuntimeState,
    UserRecord,
    utc_now,
)
from waloader.domain.transitions import InvalidStateTransition, transition_runtime

__all__ = [
    "AppRecord",
    "ArchiveConflict",
    "ArchiveImportMode",
    "ArchiveImportPlan",
    "ArchivePurpose",
    "ArchiveScope",
    "ArchiveSelection",
    "DesiredState",
    "InvalidStateTransition",
    "Role",
    "RuntimeState",
    "UserRecord",
    "transition_runtime",
    "utc_now",
]
