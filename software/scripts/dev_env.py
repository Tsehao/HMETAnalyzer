#!/usr/bin/env python3
"""Project-only development environment and command runner.

Use ``dev_env.bat`` so process
temporary paths and Python's bytecode prefix are set before Python starts.
Managed output directories are checked against root ``TMP`` before use.
"""

from __future__ import annotations

import os
import sys

# Launchers set this before interpreter startup. Keep it disabled until all
# managed paths have been checked, then point the current process at TMP.
sys.dont_write_bytecode = True

from pathlib import Path
import subprocess
import tempfile
import uuid
from typing import Sequence


def _has_project_root_marker(path: Path) -> bool:
    return (path / "AGENTS.md").is_file() or (
        path / "docs" / "architecture" / "SOFTWARE_SCRIPTS_ORGANIZATION_PLAN.md"
    ).is_file()


def _resolve_project_layout(script_path: str | os.PathLike[str]) -> tuple[Path, Path, bool]:
    """Return project root, software root, and whether a repository root was found.

    A copied ``software/`` directory is self-contained: without one of the
    repository markers beside it, managed development files live under its
    own ``TMP`` directory.
    """
    software_root = Path(script_path).resolve().parents[1]
    repository_root = software_root.parent
    if _has_project_root_marker(repository_root):
        return repository_root, software_root, True
    return software_root, software_root, False


PROJECT_ROOT, SOFTWARE_ROOT, HAS_REPOSITORY_ROOT = _resolve_project_layout(__file__)
TASK_TMP_ROOT = PROJECT_ROOT / "TMP"
DEV_ROOT = TASK_TMP_ROOT / "dev" / "software"
HARDWARE_CACHE_FILE = DEV_ROOT / "cache" / "hardware" / "hardware_snapshot.json"

_PATH_ENV = {
    "TEMP": DEV_ROOT / "temp",
    "TMP": DEV_ROOT / "temp",
    "TMPDIR": DEV_ROOT / "temp",
    "PYTHONPYCACHEPREFIX": DEV_ROOT / "cache" / "python",
    "XDG_CACHE_HOME": DEV_ROOT / "cache" / "xdg",
    "MPLCONFIGDIR": DEV_ROOT / "cache" / "matplotlib",
    "NUMBA_CACHE_DIR": DEV_ROOT / "cache" / "numba",
    "JOBLIB_TEMP_FOLDER": DEV_ROOT / "cache" / "joblib",
    "PIP_CACHE_DIR": DEV_ROOT / "cache" / "pip",
    "PYINSTALLER_CONFIG_DIR": DEV_ROOT / "cache" / "pyinstaller",
    "TORCH_HOME": DEV_ROOT / "cache" / "torch",
    "YOLO_CONFIG_DIR": DEV_ROOT / "cache" / "ultralytics",
    "TORCHINDUCTOR_CACHE_DIR": DEV_ROOT / "cache" / "torchinductor",
    "TRITON_CACHE_DIR": DEV_ROOT / "cache" / "triton",
    "CUPY_CACHE_DIR": DEV_ROOT / "cache" / "cupy",
    "HF_HOME": DEV_ROOT / "cache" / "huggingface",
    "HUGGINGFACE_HUB_CACHE": DEV_ROOT / "cache" / "huggingface" / "hub",
    "TRANSFORMERS_CACHE": DEV_ROOT / "cache" / "huggingface" / "transformers",
    "HMET_LOG_DIR": DEV_ROOT / "logs",
    "HMET_DEV_BUILD_ROOT": DEV_ROOT / "build",
    "HMET_DEV_DIST_ROOT": DEV_ROOT / "dist",
    "HMET_DEV_PYTEST_CACHE": DEV_ROOT / "cache" / "pytest",
}


def _is_reparse_point(path: Path) -> bool:
    """Return whether an existing path is a symlink/junction/reparse point."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if path.is_symlink():
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    reparse_flag = getattr(__import__("stat"), "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attributes & reparse_flag)


def validate_managed_path(path: str | os.PathLike[str]) -> Path:
    """Resolve and validate a path below project ``TMP`` without following links."""
    candidate = Path(path)
    if not candidate.is_absolute():
        raise ValueError(f"Managed output path must be absolute: {candidate}")

    project_root = PROJECT_ROOT.resolve()
    tmp_root = (project_root / "TMP")
    # The output root itself is required to be the real project TMP directory.
    if _is_reparse_point(tmp_root):
        raise RuntimeError(f"Project TMP cannot be a symlink or reparse point: {tmp_root}")

    lexical_candidate = Path(os.path.abspath(candidate))
    try:
        relative = lexical_candidate.relative_to(tmp_root)
    except ValueError as exc:
        raise RuntimeError(f"Managed output escapes project TMP: {candidate}") from exc

    current = tmp_root
    for part in relative.parts:
        current = current / part
        if _is_reparse_point(current):
            raise RuntimeError(f"Managed output crosses a symlink or reparse point: {current}")

    resolved = candidate.resolve(strict=False)
    try:
        resolved.relative_to(tmp_root.resolve(strict=False))
    except ValueError as exc:
        raise RuntimeError(f"Resolved managed output escapes project TMP: {resolved}") from exc
    return resolved


def _ensure_managed_dir(path: Path) -> Path:
    validated = validate_managed_path(path)
    validated.mkdir(parents=True, exist_ok=True)
    return validate_managed_path(validated)


def configure_environment(*, current_process: bool = True) -> dict[str, str]:
    """Create managed directories and return a process-scoped environment."""
    # Verify the task root itself before creating any children. This blocks a
    # pre-existing TMP junction from redirecting launcher writes elsewhere.
    if _is_reparse_point(TASK_TMP_ROOT):
        raise RuntimeError(f"Project TMP cannot be a symlink or reparse point: {TASK_TMP_ROOT}")
    TASK_TMP_ROOT.mkdir(parents=True, exist_ok=True)
    if TASK_TMP_ROOT.resolve(strict=False) != PROJECT_ROOT.resolve() / "TMP":
        raise RuntimeError(f"Project TMP does not resolve to its in-project location: {TASK_TMP_ROOT}")

    run_id = uuid.uuid4().hex
    pytest_root = validate_managed_path(TASK_TMP_ROOT / "pytest")
    for _attempt in range(20):
        pytest_base_temp = validate_managed_path(
            pytest_root / uuid.uuid4().hex[:8]
        )
        if not pytest_base_temp.exists():
            break
    else:
        raise RuntimeError("Unable to allocate a unique short pytest basetemp under TMP/pytest")
    coverage_file = DEV_ROOT / "cache" / "coverage" / f".coverage-{run_id}"
    directories = {
        DEV_ROOT / "temp",
        DEV_ROOT / "cache" / "python",
        DEV_ROOT / "cache" / "ultralytics",
        HARDWARE_CACHE_FILE.parent,
    }
    for directory in sorted(directories, key=lambda item: len(item.parts)):
        _ensure_managed_dir(directory)

    environment = os.environ.copy()
    for key in (
        "HMET_WORKSPACE_ROOT",
        "HMET_HARDWARE_CACHE_FILE",
        "HMET_PROJECT_PATH_MAP",
    ):
        environment.pop(key, None)
    for key, value in _PATH_ENV.items():
        environment[key] = str(validate_managed_path(value))
    environment["HMET_DEV_PYTEST_BASETEMP"] = str(validate_managed_path(pytest_base_temp))
    environment["COVERAGE_FILE"] = str(validate_managed_path(coverage_file))
    environment["HMET_DEV_ROOT"] = str(validate_managed_path(DEV_ROOT))
    environment["HMET_PROJECT_ROOT"] = str(PROJECT_ROOT.resolve())
    bundled_bin = (SOFTWARE_ROOT / "bin").resolve()
    existing_path = environment.get("PATH", "")
    path_parts = [str(bundled_bin)] if bundled_bin else []
    seen = set()
    deduped = []
    for part in path_parts + existing_path.split(os.pathsep):
        cleaned = part.strip()
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            deduped.append(cleaned)
    final_path = os.pathsep.join(deduped)
    if len(final_path) > 32000:
        final_path = final_path[:32000].rsplit(os.pathsep, 1)[0]
    environment["PATH"] = final_path
    # The bootstrap interpreter started with bytecode disabled. Once all
    # targets are validated, child interpreters may use the verified prefix.
    environment.pop("PYTHONDONTWRITEBYTECODE", None)

    if current_process:
        for key in (
            "HMET_WORKSPACE_ROOT",
            "HMET_HARDWARE_CACHE_FILE",
            "HMET_PROJECT_PATH_MAP",
        ):
            os.environ.pop(key, None)
        os.environ.update(environment)
        os.environ.pop("PYTHONDONTWRITEBYTECODE", None)
        sys.pycache_prefix = environment["PYTHONPYCACHEPREFIX"]
        sys.dont_write_bytecode = False
        tempfile.tempdir = environment["TEMP"]
    return environment


def configure_source_app_environment(
    environment: dict[str, str] | None = None, *, current_process: bool = False
) -> dict[str, str]:
    """Add the development workspace only to a source-app launch environment."""
    configured = os.environ.copy() if environment is None else dict(environment)
    _ensure_managed_dir(HARDWARE_CACHE_FILE.parent)
    repository_data = PROJECT_ROOT / "data"
    if PROJECT_ROOT != SOFTWARE_ROOT and repository_data.is_dir():
        workspace_root = repository_data.resolve()
    else:
        workspace_root = (SOFTWARE_ROOT / "workspace").resolve()
    configured["HMET_WORKSPACE_ROOT"] = str(workspace_root)
    configured["HMET_HARDWARE_CACHE_FILE"] = str(
        validate_managed_path(HARDWARE_CACHE_FILE)
    )
    configured.pop("HMET_PROJECT_PATH_MAP", None)
    path_map = repository_data / "project_path_migrations.json"
    if workspace_root == repository_data.resolve() and path_map.is_file():
        configured["HMET_PROJECT_PATH_MAP"] = str(path_map.resolve())
    if current_process:
        for key in (
            "HMET_WORKSPACE_ROOT",
            "HMET_HARDWARE_CACHE_FILE",
            "HMET_PROJECT_PATH_MAP",
        ):
            os.environ.pop(key, None)
        for key in (
            "HMET_WORKSPACE_ROOT",
            "HMET_HARDWARE_CACHE_FILE",
            "HMET_PROJECT_PATH_MAP",
        ):
            if key in configured:
                os.environ[key] = configured[key]
    return configured


def managed_output_path(kind: str, *parts: str, create: bool = True) -> Path:
    """Return a validated build/dist output path under project TMP."""
    if kind not in {"build", "dist"}:
        raise ValueError("kind must be 'build' or 'dist'")
    result = Path(os.environ.get(f"HMET_DEV_{kind.upper()}_ROOT", DEV_ROOT / kind))
    for part in parts:
        if Path(part).is_absolute() or part in {".", ".."} or ".." in Path(part).parts:
            raise ValueError(f"Output path component must be relative and contained: {part}")
        result /= part
    result = validate_managed_path(result)
    if create:
        result.mkdir(parents=True, exist_ok=True)
        result = validate_managed_path(result)
    return result


def managed_output_file(
    path: str | os.PathLike[str], *, category: str = "reports", create_parent: bool = True
) -> Path:
    """Resolve an output file inside project TMP, treating relative paths as category-relative."""
    candidate = Path(path).expanduser()
    category_path = Path(category)
    if category_path.is_absolute() or ".." in category_path.parts:
        raise ValueError(f"Output category must be a contained relative path: {category}")
    if not candidate.is_absolute():
        candidate = DEV_ROOT / category_path / candidate
    result = validate_managed_path(candidate)
    if create_parent:
        _ensure_managed_dir(result.parent)
    return result


def _run(command: Sequence[str], environment: dict[str, str]) -> int:
    if not command:
        raise ValueError("A command is required")
    return subprocess.run(list(command), cwd=SOFTWARE_ROOT, env=environment).returncode


def _run_app(args: list[str], environment: dict[str, str]) -> int:
    environment = configure_source_app_environment(environment)
    if args and args[0] == "--check":
        check = (
            "import sys; from pathlib import Path; "
            "sys.path.insert(0, str(Path('src').resolve())); "
            "from hmet_analyzer.app.main import run; "
            "print('HMET source entry point OK'); "
            "print('Python: ' + sys.executable)"
        )
        return _run([sys.executable, "-c", check], environment)
    script = SOFTWARE_ROOT / "scripts" / "app" / "run_app.py"
    validate_managed_path(Path(environment["TEMP"]))
    return _run([sys.executable, str(script), *args], environment)


def _run_sandbox(args: list[str], environment: dict[str, str]) -> int:
    script = SOFTWARE_ROOT / "scripts" / "app" / "run_ui_sandbox.py"
    validate_managed_path(Path(environment["TEMP"]))
    return _run([sys.executable, str(script), *args], environment)


def _run_pytest(args: list[str], environment: dict[str, str]) -> int:
    environment = dict(environment)
    for key in (
        "HMET_WORKSPACE_ROOT",
        "HMET_HARDWARE_CACHE_FILE",
        "HMET_PROJECT_PATH_MAP",
    ):
        environment.pop(key, None)
    base_temp = validate_managed_path(environment["HMET_DEV_PYTEST_BASETEMP"])
    cache_dir = validate_managed_path(environment["HMET_DEV_PYTEST_CACHE"])
    coverage_file = validate_managed_path(environment["COVERAGE_FILE"])
    # pytest creates --basetemp itself but needs its parent to exist. A short,
    # unique ID keeps tmp_path descendants below Windows MAX_PATH budgets.
    _ensure_managed_dir(base_temp.parent)
    _ensure_managed_dir(coverage_file.parent)
    command = [
        sys.executable,
        "-m",
        "pytest",
        *args,
        "--basetemp",
        str(base_temp),
        "-o",
        f"cache_dir={cache_dir}",
    ]
    return _run(command, environment)


def _usage() -> str:
    return """Usage: python scripts/dev_env.py <command> [arguments]

Commands:
  app [--check]            Launch HMET from source, or import-check its entry point.
  sandbox [sandbox args]   Launch the Pure UI Sandbox (no HeadGazeEngine / no disk project).
  pytest [pytest args]     Run pytest with root-TMP basetemp and cache paths.
  run <command> [...]    Run a command from software/ with the managed environment.
  show                   Print validated project TMP output directories.

Prefer dev_env.bat so path variables are set before Python starts.
"""


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments or arguments[0] in {"-h", "--help", "help"}:
        print(_usage())
        return 0

    command, rest = arguments[0], arguments[1:]
    environment = configure_environment()
    if command == "app":
        return _run_app(rest, environment)
    if command == "sandbox":
        return _run_sandbox(rest, environment)
    if command == "pytest":
        return _run_pytest(rest, environment)
    if command == "run":
        if rest and rest[0] == "--":
            rest = rest[1:]
        return _run(rest, environment)
    if command == "show":
        for key, value in sorted(environment.items()):
            if key in _PATH_ENV or key in {
                "COVERAGE_FILE",
                "HMET_DEV_PYTEST_BASETEMP",
                "HMET_DEV_ROOT",
                "HMET_HARDWARE_CACHE_FILE",
                "HMET_PROJECT_ROOT",
                "HMET_WORKSPACE_ROOT",
            }:
                print(f"{key}={value}")
        return 0
    print(f"Unknown command: {command}\n\n{_usage()}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
