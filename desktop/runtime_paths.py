"""Resolve immutable resources and mutable desktop data without using CWD."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import sys
import time
from typing import Any, Literal
from uuid import uuid4


APP_DIRECTORY_NAME = "FormingGrinderCAD"
DESKTOP_MODE_ENV = "CAD_DESKTOP_MODE"
APP_DATA_ROOT_ENV = "CAD_APP_DATA_ROOT"
RESOURCE_ROOT_ENV = "CAD_RESOURCE_ROOT"
STORAGE_MODE_ENV = "CAD_STORAGE_MODE"
StorageMode = Literal["compact", "full"]
VALID_STORAGE_MODES: tuple[StorageMode, ...] = ("compact", "full")
DEFAULT_LOG_MAX_BYTES = 1_048_576
_ATOMIC_REPLACE_ATTEMPTS = 8
_ATOMIC_READ_ATTEMPTS = 6
_RETRY_BASE_DELAY_SECONDS = 0.015
_RETRY_MAX_DELAY_SECONDS = 0.2


@dataclass(frozen=True)
class RuntimePaths:
    resource_root: Path
    app_data_root: Path
    tasks: Path
    output: Path
    temp: Path
    logs: Path
    settings: Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def is_desktop_mode() -> bool:
    return is_frozen() or os.getenv(DESKTOP_MODE_ENV, "").lower() in {"1", "true", "yes"}


def resource_root() -> Path:
    """Return the versioned, read-only application resource directory."""
    configured = os.getenv(RESOURCE_ROOT_ENV)
    if configured:
        return Path(configured).expanduser().resolve()
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        return Path(bundle_root).resolve()
    return Path(__file__).resolve().parents[1]


def default_app_data_root() -> Path:
    configured = os.getenv(APP_DATA_ROOT_ENV)
    if configured:
        return Path(configured).expanduser().resolve()
    if not is_desktop_mode():
        # Preserve the source-development location while avoiding dependence on CWD.
        return resource_root() / "output" / "web_tasks"
    if sys.platform == "win32":
        local_app_data = os.getenv("LOCALAPPDATA")
        if not local_app_data:
            raise RuntimeError("Windows 桌面运行时缺少 LOCALAPPDATA。")
        return Path(local_app_data) / APP_DIRECTORY_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_DIRECTORY_NAME
    return Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local" / "share")) / APP_DIRECTORY_NAME


def get_runtime_paths(*, create: bool = True, migrate: bool = True) -> RuntimePaths:
    root = default_app_data_root()
    if is_desktop_mode():
        paths = RuntimePaths(
            resource_root=resource_root(),
            app_data_root=root,
            tasks=root / "tasks",
            output=root / "output",
            temp=root / "temp",
            logs=root / "logs",
            settings=root / "settings.json",
        )
    else:
        paths = RuntimePaths(
            resource_root=resource_root(),
            app_data_root=root,
            tasks=root,
            output=root,
            temp=root / ".temp",
            logs=root / ".logs",
            settings=root / "settings.json",
        )
    if create:
        for directory in (paths.app_data_root, paths.tasks, paths.output, paths.temp, paths.logs):
            directory.mkdir(parents=True, exist_ok=True)
        if migrate and is_desktop_mode():
            migrate_legacy_tasks(paths)
    return paths


def make_short_temp_path(target: Path) -> Path:
    """Build a compact fixed-length temp filename in target's parent directory.

    Avoids duplicating long target filenames that can exceed Windows MAX_PATH
    (260) or POSIX NAME_MAX (255 bytes).
    """
    return target.with_name(f".cadtmp.{os.getpid()}.{uuid4().hex[:12]}.tmp")


def replace_with_retry(
    source: Path,
    target: Path,
    *,
    max_attempts: int = _ATOMIC_REPLACE_ATTEMPTS,
    base_delay: float = _RETRY_BASE_DELAY_SECONDS,
) -> None:
    """Atomically replace target with source, retrying transient Windows locks."""
    for attempt in range(max(1, max_attempts)):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt >= max_attempts - 1:
                raise
            time.sleep(min(base_delay * (2**attempt), _RETRY_MAX_DELAY_SECONDS))


def atomic_write_text(
    target: Path,
    content: str,
    *,
    encoding: str = "utf-8",
    max_attempts: int = _ATOMIC_REPLACE_ATTEMPTS,
    base_delay: float = _RETRY_BASE_DELAY_SECONDS,
) -> None:
    """Atomically write text using a short unique temp file and bounded Windows retry."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = make_short_temp_path(target)
    try:
        temporary.write_text(content, encoding=encoding)
        replace_with_retry(
            temporary,
            target,
            max_attempts=max_attempts,
            base_delay=base_delay,
        )
    except BaseException:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def read_text_with_retry(
    path: Path,
    *,
    encoding: str = "utf-8",
    max_attempts: int = _ATOMIC_READ_ATTEMPTS,
    base_delay: float = _RETRY_BASE_DELAY_SECONDS,
) -> str:
    """Read a UTF-8 file while retrying transient Windows PermissionError locks."""
    for attempt in range(max(1, max_attempts)):
        try:
            return path.read_text(encoding=encoding)
        except FileNotFoundError:
            raise
        except PermissionError:
            if attempt >= max_attempts - 1:
                raise
            time.sleep(min(base_delay * (2**attempt), _RETRY_MAX_DELAY_SECONDS))
    raise OSError(f"Unable to read {path}")


def append_bounded_log(
    log_path: Path,
    text: str,
    *,
    max_bytes: int = DEFAULT_LOG_MAX_BYTES,
) -> None:
    """Append log text with simple single-backup size rotation."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if log_path.is_file() and log_path.stat().st_size >= max_bytes:
            rotated = log_path.with_name(f"{log_path.name}.1")
            try:
                os.replace(log_path, rotated)
            except OSError:
                pass
    except OSError:
        pass
    with log_path.open("a", encoding="utf-8") as stream:
        stream.write(text)


def migrate_legacy_tasks(paths: RuntimePaths) -> int:
    """Copy legacy source-mode tasks once; never remove or overwrite originals."""
    marker = paths.app_data_root / ".legacy_tasks_migrated.json"
    if marker.exists():
        return 0
    legacy_root = paths.resource_root / "output" / "web_tasks"
    copied = 0
    if legacy_root.is_dir() and legacy_root.resolve() != paths.tasks.resolve():
        for source in legacy_root.iterdir():
            if not source.is_dir() or source.is_symlink():
                continue
            destination = paths.tasks / source.name
            if destination.exists():
                continue
            shutil.copytree(source, destination)
            _rebase_migrated_task_reports(source, destination)
            copied += 1
    atomic_write_text(
        marker,
        json.dumps({"source": str(legacy_root), "copied_tasks": copied}, ensure_ascii=False, indent=2),
    )
    return copied


def _rebase_migrated_task_reports(source_task_dir: Path, destination_task_dir: Path) -> None:
    """Rebase absolute artifact paths inside migrated report JSON files."""
    source_candidates = (source_task_dir, source_task_dir.resolve())
    destination_resolved = destination_task_dir.resolve()
    for report_path in destination_task_dir.glob("**/*_report.json"):
        if report_path.is_symlink():
            continue
        try:
            payload = json.loads(read_text_with_retry(report_path))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        changed = False
        paths_map = payload.get("paths")
        if isinstance(paths_map, dict):
            for key, raw_value in list(paths_map.items()):
                rebased = _rebase_path_value(raw_value, source_candidates, destination_resolved)
                if rebased is not None and rebased != raw_value:
                    paths_map[key] = rebased
                    changed = True
        for top_key in ("debug_dxf", "release_dxf", "release_dwg", "preview_png"):
            if top_key in payload:
                rebased = _rebase_path_value(payload[top_key], source_candidates, destination_resolved)
                if rebased is not None and rebased != payload[top_key]:
                    payload[top_key] = rebased
                    changed = True
        inspection = payload.get("inspection")
        if isinstance(inspection, dict) and "dxf_path" in inspection:
            rebased = _rebase_path_value(inspection["dxf_path"], source_candidates, destination_resolved)
            if rebased is not None and rebased != inspection["dxf_path"]:
                inspection["dxf_path"] = rebased
                changed = True
        if changed:
            try:
                atomic_write_text(
                    report_path,
                    json.dumps(payload, ensure_ascii=False, indent=2),
                )
            except OSError:
                pass


def _rebase_path_value(
    raw_value: Any,
    source_candidates: tuple[Path, ...],
    destination_resolved: Path,
) -> str | None:
    if not isinstance(raw_value, str) or not raw_value.strip():
        return None
    raw_path = Path(raw_value)
    for source_root in source_candidates:
        for candidate in (raw_path, raw_path.resolve(strict=False)):
            try:
                relative = candidate.relative_to(source_root)
            except ValueError:
                continue
            rebased = (destination_resolved / relative).resolve(strict=False)
            if rebased.is_relative_to(destination_resolved) and rebased.exists():
                return str(rebased)
    # Fallback: match unique filename inside migrated task directory.
    basename = Path(raw_value.replace("\\", "/")).name
    if basename:
        matches = [
            item.resolve()
            for item in destination_resolved.rglob("*")
            if item.is_file() and not item.is_symlink() and item.name == basename
        ]
        if len(matches) == 1 and matches[0].is_relative_to(destination_resolved):
            return str(matches[0])
    return None


def default_storage_mode() -> StorageMode:
    """Resolve the default post-delivery storage mode when not saved in settings."""
    configured = os.getenv(STORAGE_MODE_ENV, "").strip().lower()
    if configured in VALID_STORAGE_MODES:
        return configured  # type: ignore[return-value]
    return "compact" if is_desktop_mode() else "full"


def read_settings(paths: RuntimePaths | None = None) -> dict[str, object]:
    target = (paths or get_runtime_paths(create=False, migrate=False)).settings
    try:
        payload = json.loads(read_text_with_retry(target))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def get_storage_mode(
    paths: RuntimePaths | None = None,
    *,
    settings: dict[str, object] | None = None,
) -> StorageMode:
    """Return the effective storage mode from settings.json or runtime defaults."""
    payload = settings if settings is not None else read_settings(paths)
    raw = payload.get("storage_mode")
    if isinstance(raw, str):
        normalized = raw.strip().lower()
        if normalized in VALID_STORAGE_MODES:
            return normalized  # type: ignore[return-value]
    return default_storage_mode()


def write_settings(payload: dict[str, object], paths: RuntimePaths | None = None) -> None:
    target = (paths or get_runtime_paths()).settings
    atomic_write_text(target, json.dumps(payload, ensure_ascii=False, indent=2))


def clear_runtime_temp(paths: RuntimePaths | None = None) -> None:
    """Clear only the disposable temp directory, never tasks or formal output."""
    runtime = paths or get_runtime_paths()
    if runtime.temp.exists():
        for entry in runtime.temp.iterdir():
            try:
                if entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry)
                else:
                    entry.unlink(missing_ok=True)
            except OSError:
                continue
