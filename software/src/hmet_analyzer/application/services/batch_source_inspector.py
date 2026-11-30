from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from hmet_analyzer.application.dto.project import (
    BatchSourceCheckView,
    RecordingSourceCheckView,
)
from hmet_analyzer.application.ports.import_port import ImportPort

_IGNORED_CHILD_DIRS = frozenset(
    {"projects", ".staging", "staging", ".hmet_staging", ".cache", "__pycache__"}
)


def _list_child_dirs(directory: Path) -> list[Path]:
    return sorted(
        (
            path
            for path in directory.iterdir()
            if path.is_dir()
            and not path.is_symlink()
            and not path.name.startswith(".")
            and path.name.casefold() not in _IGNORED_CHILD_DIRS
        ),
        key=lambda path: path.name.casefold(),
    )


class BatchSourceInspector:
    """Coordinate per-folder backend checks without owning device rules."""

    _STATUS_ORDER = {"blocked": 0, "warning": 1, "ready": 2}

    def __init__(self, import_port: ImportPort) -> None:
        self._import_port = import_port

    def _inspect_child_or_nested(
        self, child: Path, adapter_id: str
    ) -> list[RecordingSourceCheckView]:
        direct = self._import_port.quick_inspect_source_files(child, adapter_id)
        if direct.import_eligible or direct.required_found:
            return [direct]
        grandchildren = _list_child_dirs(child)
        if not grandchildren:
            return [direct]
        nested_checks = [
            self._import_port.quick_inspect_source_files(grandchild, adapter_id)
            for grandchild in grandchildren
        ]
        if any(item.import_eligible or item.required_found for item in nested_checks):
            return [
                replace(item, group_name=f"{child.name}/{item.group_name}")
                for item in nested_checks
            ]
        return [direct]

    def inspect(self, parent_dir: Path, adapter_id: str) -> BatchSourceCheckView:
        parent = parent_dir.resolve()
        # A recording may itself contain auxiliary subfolders.  Ask the V01
        # file-inventory service about the selected folder first: if it owns
        # any required device files, it is one recording rather than a batch
        # parent.  This prevents a valid Test1-style folder from being
        # mistaken for a collection of unrelated subfolders.
        selected_folder = self._import_port.quick_inspect_source_files(parent, adapter_id)
        children = _list_child_dirs(parent)
        # A batch parent normally contains one recording per direct child.  If
        # it has no child folders, treat the selected folder itself as a
        # single recording.  This makes the file picker forgiving without
        # teaching the GUI about any device-specific filenames.
        if selected_folder.required_found and children:
            alternate_groups = tuple(
                group
                for path in children
                for group in self._inspect_child_or_nested(path, adapter_id)
            )
            if any(group.import_eligible for group in alternate_groups):
                return BatchSourceCheckView(
                    parent,
                    adapter_id,
                    (selected_folder,),
                    hierarchy_ambiguous=True,
                    alternate_groups=alternate_groups,
                )
        if selected_folder.required_found or not children:
            groups = [selected_folder]
        else:
            groups = [
                group
                for path in children
                for group in self._inspect_child_or_nested(path, adapter_id)
            ]
        groups.sort(
            key=lambda item: (
                self._STATUS_ORDER.get(item.status, 99),
                item.group_name.casefold(),
            )
        )
        return BatchSourceCheckView(parent, adapter_id, tuple(groups))
