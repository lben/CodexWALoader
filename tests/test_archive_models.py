from __future__ import annotations

import pytest

from waloader.domain import (
    ArchiveConflict,
    ArchiveImportMode,
    ArchiveImportPlan,
    ArchivePurpose,
    ArchiveScope,
    ArchiveSelection,
)


def test_archive_scope_semantics() -> None:
    full = ArchiveSelection(ArchiveScope.FULL)
    assert full.includes_platform
    assert full.includes_apps
    assert full.includes_app_data

    platform = ArchiveSelection(ArchiveScope.PLATFORM)
    assert platform.includes_platform
    assert not platform.includes_apps
    assert not platform.includes_app_data

    definitions = ArchiveSelection(ArchiveScope.APPS, ("alpha", "beta"))
    assert not definitions.includes_platform
    assert definitions.includes_apps
    assert not definitions.includes_app_data

    with_data = ArchiveSelection(ArchiveScope.APPS_WITH_DATA, all_apps=True)
    assert with_data.includes_apps
    assert with_data.includes_app_data
    assert ArchivePurpose.FACTORY_RESET.value == "factory-reset"


@pytest.mark.parametrize(
    "selection",
    [
        ArchiveSelection,
    ],
)
def test_archive_selection_rejects_ambiguous_or_invalid_app_sets(
    selection: type[ArchiveSelection],
) -> None:
    with pytest.raises(ValueError, match="either selected apps or all apps"):
        selection(ArchiveScope.APPS)
    with pytest.raises(ValueError, match="either selected apps or all apps"):
        selection(ArchiveScope.APPS, ("alpha",), all_apps=True)
    with pytest.raises(ValueError, match="do not select apps"):
        selection(ArchiveScope.FULL, ("alpha",))
    with pytest.raises(ValueError, match="unique"):
        selection(ArchiveScope.APPS, ("Alpha", "alpha"))
    with pytest.raises(ValueError, match="trimmed"):
        selection(ArchiveScope.APPS, (" alpha",))


def test_import_plan_is_blocked_by_conflicts() -> None:
    selection = ArchiveSelection(ArchiveScope.APPS, ("alpha",))
    conflict = ArchiveConflict("slug", "alpha", "alpha", "choose-new-slug")
    plan = ArchiveImportPlan(
        archive_id="archive-id",
        archive_name="archive",
        manifest_sha256="a" * 64,
        mode=ArchiveImportMode.APP_MERGE,
        selection=selection,
        source_apps=("alpha",),
        required_bytes=10,
        replaced_items=(),
        conflicts=(conflict,),
        external_prerequisites=(),
    )
    assert not plan.applicable
