"""Filesystem persistence for immutable mapping versions and review records.

The existing V01 application persists recording artifacts as JSON/Parquet.  This
store follows the same convention and keeps the version graph in one atomic JSON
document so a child version and its branch head cannot be published separately.
"""

from __future__ import annotations

from contextlib import contextmanager
import errno
from pathlib import Path
import time

try:  # pragma: no cover - POSIX runtimes use fcntl
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

try:  # pragma: no cover - Windows runtimes use msvcrt
    import msvcrt
except ImportError:  # pragma: no cover
    msvcrt = None

from pydantic import BaseModel, ConfigDict, Field

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.aoi.models import (
    PUBLISHED_MAPPING_FILE_NAME,
    CorrectionRequest,
    MappingBranch,
    MappingVersion,
    PublishedMappingPointer,
    ReviewBatch,
    ReviewEditDraft,
    ReviewIssue,
    ReviewSession,
)
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore


class MappingGraph(BaseModel):
    """Atomic JSON payload containing one recording's mapping graph."""

    model_config = ConfigDict(extra="forbid")

    versions: list[MappingVersion] = Field(default_factory=list)
    branches: list[MappingBranch] = Field(default_factory=list)
    # Explicit recording-level publication pointer. Older graph files do not
    # contain this field; the default keeps them readable.
    published_version_id: str | None = None


class _ReviewSessionIndex(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sessions: list[ReviewSession] = Field(default_factory=list)


class _ReviewIssueIndex(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issues: list[ReviewIssue] = Field(default_factory=list)


class _CorrectionRequestIndex(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requests: list[CorrectionRequest] = Field(default_factory=list)


class _ReviewDraftIndex(BaseModel):
    model_config = ConfigDict(extra="forbid")

    drafts: list[ReviewEditDraft] = Field(default_factory=list)


class _ReviewBatchIndex(BaseModel):
    model_config = ConfigDict(extra="forbid")

    batches: list[ReviewBatch] = Field(default_factory=list)


class MappingVersionStore:
    """Persist mapping lineage and review records below a recording directory."""

    def __init__(self, store: FilesystemStore) -> None:
        self._store = store

    def _review_dir(self, project_id: str, recording_id: str) -> Path:
        path = self._store.recording_path(project_id, recording_id) / "derived" / "aoi" / "review"
        return path

    def _graph_path(self, project_id: str, recording_id: str) -> Path:
        return self._review_dir(project_id, recording_id) / "mapping_graph.json"

    def _sessions_path(self, project_id: str, recording_id: str) -> Path:
        return self._review_dir(project_id, recording_id) / "review_sessions.json"

    def _issues_path(self, project_id: str, recording_id: str) -> Path:
        return self._review_dir(project_id, recording_id) / "review_issues.json"

    def _corrections_path(self, project_id: str, recording_id: str) -> Path:
        return self._review_dir(project_id, recording_id) / "correction_requests.json"

    def _drafts_path(self, project_id: str, recording_id: str) -> Path:
        return self._review_dir(project_id, recording_id) / "review_edit_drafts.json"

    def _batches_path(self, project_id: str, recording_id: str) -> Path:
        return self._review_dir(project_id, recording_id) / "review_batches.json"

    def _project_batches_path(self, project_id: str) -> Path:
        """Return the optional project-level index for cross-recording batches."""
        return self._store.project_path(project_id) / "derived" / "aoi" / "review_batches.json"

    def published_mapping_path(self, project_id: str, recording_id: str) -> Path:
        """Return the recording-level pointer to the published Review record.

        AOI Review writes this file only when the operator confirms the whole
        recording; every consumer (Epoch, statistics, default mapping load)
        resolves its version through the pointer instead of guessing the
        latest mapping run.
        """
        return (
            self._store.recording_path(project_id, recording_id)
            / "derived"
            / "aoi"
            / PUBLISHED_MAPPING_FILE_NAME
        )

    def load_published_mapping(
        self, project_id: str, recording_id: str
    ) -> PublishedMappingPointer | None:
        path = self.published_mapping_path(project_id, recording_id)
        if not path.exists():
            return None
        return self._store.read_json_model(path, PublishedMappingPointer)

    def save_published_mapping(
        self,
        project_id: str,
        recording_id: str,
        pointer: PublishedMappingPointer,
    ) -> PublishedMappingPointer:
        """Atomically replace the published-mapping pointer."""
        self._store.write_json_atomic(
            self.published_mapping_path(project_id, recording_id), pointer
        )
        return pointer

    @contextmanager
    def graph_lock(self, project_id: str, recording_id: str):
        """Lock one recording's version graph across service instances.

        The lock lives beside the graph and is intentionally acquired by the
        caller around the complete read → validate → artifact move → graph
        save sequence.  A process-local mutex would not protect two engine
        instances, which is why this uses the filesystem advisory lock.
        """

        lock_path = self._review_dir(project_id, recording_id) / "mapping_graph.lock"
        if fcntl is None and msvcrt is None:
            raise RuntimeError(
                "AOI mapping revision commits require filesystem locking; "
                "this runtime has no supported locking implementation."
            )
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        if fcntl is not None:
            with lock_path.open("a+") as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            return

        # msvcrt locks a byte range, so ensure byte zero exists before acquiring
        # the exclusive lock. Nonblocking retries wait without a fixed retry
        # limit, while the OS releases the lock automatically if a process exits.
        assert msvcrt is not None
        with lock_path.open("a+b") as handle:
            handle.seek(0, 2)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            while True:
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as error:
                    if error.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                        raise
                    time.sleep(0.05)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

    def load_graph(self, project_id: str, recording_id: str) -> MappingGraph:
        path = self._graph_path(project_id, recording_id)
        if not path.exists():
            return MappingGraph()
        return self._store.read_json_model(path, MappingGraph)

    def save_graph(self, project_id: str, recording_id: str, graph: MappingGraph) -> MappingGraph:
        self._validate_graph(graph)
        self._store.write_json_atomic(self._graph_path(project_id, recording_id), graph)
        return graph

    def list_versions(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str | None = None,
    ) -> list[MappingVersion]:
        versions = self.load_graph(project_id, recording_id).versions
        if mapping_run_id is None:
            return list(versions)
        return [version for version in versions if version.mapping_run_id == mapping_run_id]

    def get_version(self, project_id: str, recording_id: str, version_id: str) -> MappingVersion | None:
        return next(
            (
                version
                for version in self.load_graph(project_id, recording_id).versions
                if version.version_id == version_id
            ),
            None,
        )

    def list_branches(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str | None = None,
    ) -> list[MappingBranch]:
        branches = self.load_graph(project_id, recording_id).branches
        if mapping_run_id is None:
            return list(branches)
        return [branch for branch in branches if branch.mapping_run_id == mapping_run_id]

    def get_branch(self, project_id: str, recording_id: str, branch_id: str) -> MappingBranch | None:
        return next(
            (
                branch
                for branch in self.load_graph(project_id, recording_id).branches
                if branch.branch_id == branch_id
            ),
            None,
        )

    def list_review_sessions(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str | None = None,
    ) -> list[ReviewSession]:
        sessions = self._load_index(self._sessions_path(project_id, recording_id), _ReviewSessionIndex).sessions
        if mapping_run_id is None:
            return list(sessions)
        return [session for session in sessions if session.mapping_run_id == mapping_run_id]

    def get_review_session(
        self,
        project_id: str,
        recording_id: str,
        review_session_id: str,
    ) -> ReviewSession | None:
        return next(
            (
                session
                for session in self.list_review_sessions(project_id, recording_id)
                if session.review_session_id == review_session_id
            ),
            None,
        )

    def save_review_session(
        self,
        project_id: str,
        recording_id: str,
        session: ReviewSession,
    ) -> ReviewSession:
        path = self._sessions_path(project_id, recording_id)
        index = self._load_index(path, _ReviewSessionIndex)
        existing_index = next(
            (index for index, item in enumerate(index.sessions) if item.review_session_id == session.review_session_id),
            None,
        )
        if existing_index is None:
            index.sessions.append(session)
        else:
            index.sessions[existing_index] = session
        self._store.write_json_atomic(path, index)
        return session

    def list_review_issues(
        self,
        project_id: str,
        recording_id: str,
        review_session_id: str | None = None,
    ) -> list[ReviewIssue]:
        issues = self._load_index(self._issues_path(project_id, recording_id), _ReviewIssueIndex).issues
        if review_session_id is None:
            return list(issues)
        return [issue for issue in issues if issue.review_session_id == review_session_id]

    def get_review_issue(
        self,
        project_id: str,
        recording_id: str,
        issue_id: str,
    ) -> ReviewIssue | None:
        return next(
            (
                issue
                for issue in self.list_review_issues(project_id, recording_id)
                if issue.issue_id == issue_id
            ),
            None,
        )

    def save_review_issue(
        self,
        project_id: str,
        recording_id: str,
        issue: ReviewIssue,
    ) -> ReviewIssue:
        path = self._issues_path(project_id, recording_id)
        index = self._load_index(path, _ReviewIssueIndex)
        existing_index = next(
            (index for index, item in enumerate(index.issues) if item.issue_id == issue.issue_id),
            None,
        )
        if existing_index is None:
            index.issues.append(issue)
        else:
            index.issues[existing_index] = issue
        self._store.write_json_atomic(path, index)
        return issue

    def list_correction_requests(
        self,
        project_id: str,
        recording_id: str,
        branch_id: str | None = None,
    ) -> list[CorrectionRequest]:
        requests = self._load_index(self._corrections_path(project_id, recording_id), _CorrectionRequestIndex).requests
        if branch_id is None:
            return list(requests)
        return [request for request in requests if request.branch_id == branch_id]

    def get_correction_request(
        self,
        project_id: str,
        recording_id: str,
        correction_id: str,
    ) -> CorrectionRequest | None:
        return next(
            (
                request
                for request in self.list_correction_requests(project_id, recording_id)
                if request.correction_id == correction_id
            ),
            None,
        )

    def save_correction_request(
        self,
        project_id: str,
        recording_id: str,
        request: CorrectionRequest,
    ) -> CorrectionRequest:
        path = self._corrections_path(project_id, recording_id)
        index = self._load_index(path, _CorrectionRequestIndex)
        existing_index = next(
            (index for index, item in enumerate(index.requests) if item.correction_id == request.correction_id),
            None,
        )
        if existing_index is None:
            index.requests.append(request)
        else:
            index.requests[existing_index] = request
        self._store.write_json_atomic(path, index)
        return request

    def delete_correction_request(self, project_id: str, recording_id: str, correction_id: str) -> None:
        path = self._corrections_path(project_id, recording_id)
        index = self._load_index(path, _CorrectionRequestIndex)
        index.requests = [item for item in index.requests if item.correction_id != correction_id]
        self._store.write_json_atomic(path, index)

    def list_review_drafts(
        self,
        project_id: str,
        recording_id: str,
        *,
        statuses: set[str] | None = None,
    ) -> list[ReviewEditDraft]:
        drafts = self._load_index(self._drafts_path(project_id, recording_id), _ReviewDraftIndex).drafts
        if statuses is None:
            return list(drafts)
        return [draft for draft in drafts if draft.status.value in statuses]

    def get_review_draft(
        self,
        project_id: str,
        recording_id: str,
        draft_id: str,
    ) -> ReviewEditDraft | None:
        return next(
            (draft for draft in self.list_review_drafts(project_id, recording_id) if draft.draft_id == draft_id),
            None,
        )

    def save_review_draft(
        self,
        project_id: str,
        recording_id: str,
        draft: ReviewEditDraft,
    ) -> ReviewEditDraft:
        path = self._drafts_path(project_id, recording_id)
        index = self._load_index(path, _ReviewDraftIndex)
        existing_index = next(
            (position for position, item in enumerate(index.drafts) if item.draft_id == draft.draft_id),
            None,
        )
        if existing_index is None:
            index.drafts.append(draft)
        else:
            index.drafts[existing_index] = draft
        self._store.write_json_atomic(path, index)
        return draft

    def list_review_batches(self, project_id: str) -> list[ReviewBatch]:
        """Read batches from every recording index in a project.

        Cross-recording batches are stored in a project-level index and older
        recording-scoped indexes are still scanned for compatibility.  A
        valid recording manifest remains the only source of recording
        identity, so an empty ``recordings/projects`` directory is ignored.
        """

        project_dir = self._store.project_path(project_id)
        recordings_dir = project_dir / "recordings"
        batches: list[ReviewBatch] = []
        seen_batch_ids: set[str] = set()
        project_batches_path = self._project_batches_path(project_id)
        if project_batches_path.is_file():
            try:
                project_batches = self._load_index(project_batches_path, _ReviewBatchIndex).batches
            except (OSError, ValueError, TypeError):
                project_batches = []
            for batch in project_batches:
                if batch.project_id == str(project_id):
                    batches.append(batch)
                    seen_batch_ids.add(batch.batch_id)
        if not recordings_dir.is_dir():
            return batches
        for recording_dir in sorted(recordings_dir.iterdir()):
            if not recording_dir.is_dir() or recording_dir.name.startswith("."):
                continue
            # A directory under recordings is not necessarily a recording
            # (legacy imports left a `projects/` directory behind).  Match
            # the recording picker: only a valid manifest makes it eligible.
            if not (recording_dir / "manifest.json").is_file():
                continue
            batches_path = recording_dir / "derived" / "aoi" / "review" / "review_batches.json"
            if not batches_path.is_file():
                continue
            try:
                recording_batches = self._load_index(batches_path, _ReviewBatchIndex).batches
            except (OSError, ValueError, TypeError):
                continue
            for batch in recording_batches:
                if batch.project_id != str(project_id) or batch.batch_id in seen_batch_ids:
                    continue
                seen_batch_ids.add(batch.batch_id)
                batches.append(batch)
        return batches

    def get_review_batch(
        self,
        project_id: str,
        recording_id: str,
        batch_id: str,
    ) -> ReviewBatch | None:
        project_batch = self.get_project_review_batch(project_id, batch_id)
        if project_batch is not None:
            return project_batch
        return next(
            (batch for batch in self._load_index(self._batches_path(project_id, recording_id), _ReviewBatchIndex).batches if batch.batch_id == batch_id),
            None,
        )

    def save_review_batch(
        self,
        project_id: str,
        recording_id: str,
        batch: ReviewBatch,
    ) -> ReviewBatch:
        path = self._batches_path(project_id, recording_id)
        index = self._load_index(path, _ReviewBatchIndex)
        existing_index = next(
            (position for position, item in enumerate(index.batches) if item.batch_id == batch.batch_id),
            None,
        )
        if existing_index is None:
            index.batches.append(batch)
        else:
            index.batches[existing_index] = batch
        self._store.write_json_atomic(path, index)
        self.save_project_review_batch(project_id, batch)
        return batch

    def get_project_review_batch(
        self,
        project_id: str,
        batch_id: str,
    ) -> ReviewBatch | None:
        path = self._project_batches_path(project_id)
        return next(
            (
                batch
                for batch in self._load_index(path, _ReviewBatchIndex).batches
                if batch.batch_id == batch_id
            ),
            None,
        )

    def save_project_review_batch(
        self,
        project_id: str,
        batch: ReviewBatch,
    ) -> ReviewBatch:
        path = self._project_batches_path(project_id)
        index = self._load_index(path, _ReviewBatchIndex)
        existing_index = next(
            (position for position, item in enumerate(index.batches) if item.batch_id == batch.batch_id),
            None,
        )
        if existing_index is None:
            index.batches.append(batch)
        else:
            index.batches[existing_index] = batch
        self._store.write_json_atomic(path, index)
        return batch

    def find_review_batch_by_idempotency_key(
        self,
        project_id: str,
        recording_id: str,
        idempotency_key: str,
    ) -> ReviewBatch | None:
        key = str(idempotency_key or "").strip()
        if not key:
            return None
        project_batch = self.find_project_review_batch_by_idempotency_key(project_id, key)
        if project_batch is not None:
            return project_batch
        return next(
            (batch for batch in self._load_index(self._batches_path(project_id, recording_id), _ReviewBatchIndex).batches if batch.idempotency_key == key),
            None,
        )

    def find_project_review_batch_by_idempotency_key(
        self,
        project_id: str,
        idempotency_key: str,
    ) -> ReviewBatch | None:
        key = str(idempotency_key or "").strip()
        if not key:
            return None
        return next(
            (
                batch
                for batch in self._load_index(self._project_batches_path(project_id), _ReviewBatchIndex).batches
                if batch.idempotency_key == key
            ),
            None,
        )

    def _load_index(self, path: Path, model_cls):
        if not path.exists():
            return model_cls()
        return self._store.read_json_model(path, model_cls)

    def _validate_graph(self, graph: MappingGraph) -> None:
        version_ids = [version.version_id for version in graph.versions]
        if len(version_ids) != len(set(version_ids)):
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Mapping version IDs must be unique.")

        branch_ids = [branch.branch_id for branch in graph.branches]
        if len(branch_ids) != len(set(branch_ids)):
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Mapping branch IDs must be unique.")

        branch_names = [(branch.mapping_run_id, branch.name) for branch in graph.branches]
        if len(branch_names) != len(set(branch_names)):
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Mapping branch name must be unique within a mapping run.")

        approved_by_run: dict[str, int] = {}
        for version in graph.versions:
            if version.approved_for_statistics:
                approved_by_run[version.mapping_run_id] = approved_by_run.get(version.mapping_run_id, 0) + 1
        if any(count > 1 for count in approved_by_run.values()):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Only one mapping version per mapping run may be approved for statistics.",
            )

        versions_by_id = {version.version_id: version for version in graph.versions}
        for version in graph.versions:
            if version.parent_version_id is not None:
                parent = versions_by_id.get(version.parent_version_id)
                if parent is None or parent.mapping_run_id != version.mapping_run_id:
                    raise HeadGazeError(
                        ErrorCode.INVALID_ARGUMENT,
                        f"Parent version '{version.parent_version_id}' is not in the same mapping run.",
                    )
        for branch in graph.branches:
            base = versions_by_id.get(branch.base_version_id)
            head = versions_by_id.get(branch.head_version_id)
            if base is None or head is None:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Branch '{branch.name}' references a missing version.",
                )
            if base.mapping_run_id != branch.mapping_run_id or head.mapping_run_id != branch.mapping_run_id:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Branch '{branch.name}' references a different mapping run.",
                )
