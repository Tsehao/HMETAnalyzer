from __future__ import annotations

from pathlib import Path

from hmet_analyzer.application.dto.project import BatchSourceCheckView
from hmet_analyzer.application.ports.import_port import ImportPort


class BatchSourceInspector:
    """Coordinate per-folder backend checks without owning device rules."""

    _STATUS_ORDER = {"blocked": 0, "warning": 1, "ready": 2}

    def __init__(self, import_port: ImportPort) -> None:
        self._import_port = import_port

    def inspect(self, parent_dir: Path, adapter_id: str) -> BatchSourceCheckView:
        parent = parent_dir.resolve()
        # A recording may itself contain auxiliary subfolders.  Ask the V01
        # file-inventory service about the selected folder first: if it owns
        # any required device files, it is one recording rather than a batch
        # parent.  This prevents a valid Test1-style folder from being
        # mistaken for a collection of unrelated subfolders.
        selected_folder = self._import_port.quick_inspect_source_files(parent, adapter_id)
        children = sorted(
            (
                path
                for path in parent.iterdir()
                if path.is_dir()
                and not path.is_symlink()
                and path.name.casefold()
                not in {"projects", ".staging", "staging", ".hmet_staging", ".cache", "__pycache__"}
            ),
            key=lambda path: path.name.casefold(),
        )
        # A batch parent normally contains one recording per direct child.  If
        # it has no child folders, treat the selected folder itself as a
        # single recording.  This makes the file picker forgiving without
        # teaching the GUI about any device-specific filenames.
        if selected_folder.required_found and children:
            alternate_groups = tuple(
                self._import_port.quick_inspect_source_files(path, adapter_id)
                for path in children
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
                self._import_port.quick_inspect_source_files(path, adapter_id)
                for path in children
            ]
        groups.sort(
            key=lambda item: (
                self._STATUS_ORDER.get(item.status, 99),
                item.group_name.casefold(),
            )
        )
        return BatchSourceCheckView(parent, adapter_id, tuple(groups))
