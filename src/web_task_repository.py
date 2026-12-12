"""Persistence helpers for Web generation task history.

The generated task directory remains the source of truth.  This repository
only adds lifecycle metadata and reconstructs legacy records from ``input.json``
and ``report.json`` when the metadata file does not exist.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import shutil
import time
from typing import Any, Literal

from desktop.runtime_paths import StorageMode, atomic_write_text, read_text_with_retry


_LOGGER = logging.getLogger(__name__)
_DELETE_RETRY_ATTEMPTS = 3
_DELETE_RETRY_BASE_DELAY_SECONDS = 0.02


TaskStatus = Literal["running", "passed", "failed"]
TASK_STATUS_FILENAME = "task_status.json"
GENERATION_PROGRESS_FILENAME = "generation_progress.json"
LEGACY_MIN_DWG_BYTES = 4096
_EPOCH_UTC = datetime.fromtimestamp(0, tz=timezone.utc)


@dataclass(frozen=True)
class TaskCompactionResult:
    task_id: str
    eligible: bool
    compacted: bool
    storage_compacted: bool
    files_removed: int
    bytes_freed: int
    removed_files: tuple[str, ...]
    skipped_files: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "eligible": self.eligible,
            "compacted": self.compacted,
            "storage_compacted": self.storage_compacted,
            "files_removed": self.files_removed,
            "bytes_freed": self.bytes_freed,
            "removed_files": list(self.removed_files),
            "skipped_files": list(self.skipped_files),
        }


@dataclass(frozen=True)
class StorageCompactionSummary:
    tasks_scanned: int
    tasks_compacted: int
    files_removed: int
    bytes_freed: int
    skipped_files: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "tasks_scanned": self.tasks_scanned,
            "tasks_compacted": self.tasks_compacted,
            "files_removed": self.files_removed,
            "bytes_freed": self.bytes_freed,
            "skipped_files": self.skipped_files,
        }


@dataclass(frozen=True)
class StorageStats:
    storage_mode: StorageMode
    task_count: int
    total_bytes: int
    dxf_bytes: int
    dwg_bytes: int
    other_bytes: int
    reclaimable_bytes: int
    reclaimable_file_count: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "storage_mode": self.storage_mode,
            "task_count": self.task_count,
            "total_bytes": self.total_bytes,
            "dxf_bytes": self.dxf_bytes,
            "dwg_bytes": self.dwg_bytes,
            "other_bytes": self.other_bytes,
            "reclaimable_bytes": self.reclaimable_bytes,
            "reclaimable_file_count": self.reclaimable_file_count,
        }


@dataclass(frozen=True)
class _TaskCompactionPlan:
    eligible: bool
    targets: tuple[Path, ...]
    release_dxfs: tuple[Path, ...]
    has_verified_dwg: bool


@dataclass(frozen=True)
class StoredWebTask:
    task_id: str
    task_dir: Path
    created_at: str
    updated_at: str
    status: TaskStatus
    design: dict[str, Any]
    report: dict[str, Any] | None
    error: str | None
    created_by: str | None


class WebTaskRepository:
    """Read and update task records stored below one Web output root."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def initialize(
        self,
        task_dir: Path,
        *,
        task_id: str,
        created_by: str | None,
    ) -> None:
        now = _utc_now()
        self._write_status(
            task_dir,
            {
                "task_id": task_id,
                "status": "running",
                "created_at": now,
                "updated_at": now,
                "created_by": created_by,
                "error": None,
            },
        )

    def finish(
        self,
        task_dir: Path,
        *,
        status: Literal["passed", "failed"],
        error: str | None = None,
    ) -> None:
        current = _read_json(task_dir / TASK_STATUS_FILENAME) or {}
        now = _utc_now()
        self._write_status(
            task_dir,
            {
                **current,
                "task_id": task_dir.name,
                "status": status,
                "created_at": current.get("created_at", now),
                "updated_at": now,
                "created_by": current.get("created_by"),
                "error": error,
            },
        )

    def list(self) -> list[StoredWebTask]:
        if not self.root.is_dir():
            return []
        records = [
            record
            for task_dir in self.root.iterdir()
            if task_dir.is_dir()
            and not task_dir.is_symlink()
            and (record := self._read_task(task_dir)) is not None
        ]
        return sorted(
            records,
            key=lambda item: (_parse_utc_timestamp(item.created_at), item.task_id),
            reverse=True,
        )

    def get(self, task_id: str) -> StoredWebTask | None:
        if not _valid_task_id(task_id):
            return None
        task_dir = self.root / task_id
        if not task_dir.is_dir() or task_dir.is_symlink():
            return None
        return self._read_task(task_dir)

    def delete(self, task_id: str, *, raise_on_error: bool = False) -> bool:
        """Delete one validated task directory without following symlinks.

        Retries transient Windows PermissionError locks and by default skips
        persistently locked directories with a warning instead of crashing callers.
        """
        record = self.get(task_id)
        if record is None:
            return False
        for attempt in range(_DELETE_RETRY_ATTEMPTS):
            try:
                shutil.rmtree(record.task_dir)
                return True
            except FileNotFoundError:
                return False
            except PermissionError as error:
                if attempt < _DELETE_RETRY_ATTEMPTS - 1:
                    time.sleep(_DELETE_RETRY_BASE_DELAY_SECONDS * (2**attempt))
                    continue
                _LOGGER.warning("Skipping deletion of locked task %s: %s", task_id, error)
                if raise_on_error:
                    raise
                return False
            except OSError as error:
                _LOGGER.warning("Failed to delete task %s: %s", task_id, error)
                if raise_on_error:
                    raise
                return False
        return False

    def prune_expired(
        self,
        retention_days: int,
        *,
        now: datetime | None = None,
        exclude_task_ids: Collection[str] | None = None,
    ) -> tuple[list[StoredWebTask], list[str]]:
        """List once, delete expired completed tasks, and return (remaining, deleted_ids)."""
        if retention_days < 1:
            raise ValueError("retention_days must be at least 1")
        reference_time = now or datetime.now(tz=timezone.utc)
        if reference_time.tzinfo is None:
            reference_time = reference_time.replace(tzinfo=timezone.utc)
        cutoff = reference_time - timedelta(days=retention_days)
        excluded = set(exclude_task_ids) if exclude_task_ids else set()
        remaining: list[StoredWebTask] = []
        deleted: list[str] = []
        for record in self.list():
            if record.status == "running" or record.task_id in excluded:
                remaining.append(record)
                continue
            created_at = _parse_utc_timestamp(record.created_at)
            if created_at > cutoff:
                remaining.append(record)
                continue
            try:
                removed = self.delete(record.task_id)
            except (PermissionError, OSError) as error:
                _LOGGER.warning(
                    "Skipping expired task %s due to filesystem error: %s",
                    record.task_id,
                    error,
                )
                removed = False
            if removed:
                deleted.append(record.task_id)
            else:
                remaining.append(record)
        return remaining, deleted

    def delete_expired(
        self,
        retention_days: int,
        *,
        now: datetime | None = None,
        exclude_task_ids: Collection[str] | None = None,
    ) -> list[str]:
        """Delete completed tasks whose creation time is outside retention."""
        _, deleted = self.prune_expired(
            retention_days,
            now=now,
            exclude_task_ids=exclude_task_ids,
        )
        return deleted

    def _read_task(self, task_dir: Path) -> StoredWebTask | None:
        input_path = task_dir / "input.json"
        design = _read_json(input_path)
        if design is None:
            return None

        status_data = _read_json(task_dir / TASK_STATUS_FILENAME) or {}
        report_path = _find_task_report_path(task_dir)
        report = _read_json(report_path) if report_path is not None else None
        created_at = _timestamp_or_file_time(status_data.get("created_at"), input_path)
        updated_source = report_path or task_dir / TASK_STATUS_FILENAME
        if not updated_source.exists():
            updated_source = input_path
        updated_at = _timestamp_or_file_time(status_data.get("updated_at"), updated_source)
        status = _resolve_status(status_data.get("status"), report)
        error = status_data.get("error")
        if status == "failed" and not error and report is None:
            error = "任务未生成 report.json；请检查输入或重新生成。"

        return StoredWebTask(
            task_id=task_dir.name,
            task_dir=task_dir,
            created_at=created_at,
            updated_at=updated_at,
            status=status,
            design=design,
            report=report,
            error=str(error) if error else None,
            created_by=(str(status_data["created_by"]) if status_data.get("created_by") else None),
        )

    @staticmethod
    def _write_status(task_dir: Path, payload: dict[str, Any]) -> None:
        target = task_dir / TASK_STATUS_FILENAME
        atomic_write_text(target, json.dumps(payload, ensure_ascii=False, indent=2))


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(read_text_with_retry(path))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _resolve_status(raw_status: Any, report: dict[str, Any] | None) -> TaskStatus:
    if raw_status in {"running", "passed", "failed"}:
        return raw_status
    if report is not None:
        return "passed" if bool(report.get("release_allowed")) else "failed"
    return "failed"


def _parse_utc_timestamp(raw_timestamp: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
    except ValueError:
        return _EPOCH_UTC
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _timestamp_or_file_time(raw_timestamp: Any, path: Path) -> str:
    if isinstance(raw_timestamp, str):
        try:
            datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
            return raw_timestamp
        except ValueError:
            pass
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()


def _utc_now() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def _valid_task_id(task_id: str) -> bool:
    return task_id.isalnum() and len(task_id) == 12


def is_candidate_dxf_path(path: Path) -> bool:
    if path.suffix.lower() != ".dxf":
        return False
    return "正式候选" in path.name or "candidate" in path.stem.lower()


def is_debug_dxf_path(path: Path) -> bool:
    if path.suffix.lower() != ".dxf":
        return False
    stem_lower = path.stem.lower()
    return (
        "调试" in path.name
        or stem_lower in {"debug", "debug_dxf"}
        or stem_lower.endswith(("_debug", "-debug"))
    )


def resolve_task_artifact_path(raw_path: Any, resolved_task_dir: Path) -> Path | None:
    """Resolve an artifact path within task_dir without following symlinks."""
    if not raw_path:
        return None
    raw_text = str(raw_path).strip()
    if not raw_text:
        return None
    try:
        raw_candidate = Path(raw_text)
        if not raw_candidate.is_symlink():
            candidate = raw_candidate.resolve()
            if candidate.is_file() and candidate.is_relative_to(resolved_task_dir):
                return candidate
    except OSError:
        pass

    normalized = raw_text.replace("\\", "/")
    task_marker = f"/{resolved_task_dir.name}/"
    for marker, prefix in ((task_marker, ""), ("/artifacts/", "artifacts/")):
        index = normalized.rfind(marker)
        if index != -1:
            suffix = normalized[index + len(marker) :].lstrip("/")
            if suffix:
                raw_fallback = resolved_task_dir / f"{prefix}{suffix}"
                try:
                    if not raw_fallback.is_symlink():
                        fallback = raw_fallback.resolve(strict=False)
                        if fallback.is_file() and fallback.is_relative_to(resolved_task_dir):
                            return fallback
                except OSError:
                    pass

    basename = Path(normalized).name
    if basename:
        matches: list[Path] = []
        for item in resolved_task_dir.rglob("*"):
            if item.is_symlink() or item.name != basename:
                continue
            try:
                resolved = item.resolve()
            except OSError:
                continue
            if resolved.is_file() and resolved.is_relative_to(resolved_task_dir):
                matches.append(resolved)
        if len(matches) == 1:
            return matches[0]
    return None


def _find_task_report_path(task_dir: Path) -> Path | None:
    for pattern in ("**/*_report.json", "**/report.json"):
        for candidate in sorted(task_dir.glob(pattern)):
            if candidate.is_symlink() or not candidate.is_file():
                continue
            return candidate
    return None


def _is_task_dir(entry: Path) -> bool:
    if not entry.is_dir() or entry.is_symlink() or entry.name.startswith("."):
        return False
    if (entry / "input.json").is_file() or (entry / TASK_STATUS_FILENAME).is_file():
        return True
    return _find_task_report_path(entry) is not None


def _extract_dwg_export(
    report: dict[str, Any] | None,
    progress: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if isinstance(report, dict) and isinstance(report.get("dwg_export"), dict):
        return report["dwg_export"]
    if isinstance(progress, dict):
        result = progress.get("result")
        if isinstance(result, dict) and isinstance(result.get("dwg_export"), dict):
            return result["dwg_export"]
    return None


def _report_path_value(report: dict[str, Any] | None, key: str) -> Any:
    if not isinstance(report, dict):
        return None
    paths_map = report.get("paths")
    if isinstance(paths_map, dict) and paths_map.get(key):
        return paths_map.get(key)
    return report.get(key)


def _find_matching_stem_dwg(
    resolved_task_dir: Path,
    stem: str,
    *,
    preferred_dir: Path | None = None,
) -> Path | None:
    if not stem:
        return None
    if preferred_dir is not None:
        direct = preferred_dir / f"{stem}.dwg"
        try:
            if not direct.is_symlink() and direct.is_file():
                resolved = direct.resolve()
                if resolved.is_relative_to(resolved_task_dir):
                    return resolved
        except OSError:
            pass
    for candidate in sorted(resolved_task_dir.rglob("*")):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        if candidate.suffix.lower() != ".dwg" or candidate.stem != stem:
            continue
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved.is_relative_to(resolved_task_dir):
            return resolved
    return None


def find_task_release_dwg(
    task_dir: Path,
    report: dict[str, Any] | None = None,
    *,
    release_dxf: Path | None = None,
) -> Path | None:
    """Locate a non-empty formal release DWG inside task_dir, including legacy tasks."""
    if not task_dir.is_dir() or task_dir.is_symlink():
        return None
    resolved_task_dir = task_dir.resolve()

    explicit_raw = _report_path_value(report, "release_dwg")
    explicit_dwg = resolve_task_artifact_path(explicit_raw, resolved_task_dir)
    if explicit_dwg is not None and explicit_dwg.suffix.lower() == ".dwg":
        try:
            if explicit_dwg.stat().st_size > 0:
                return explicit_dwg
        except OSError:
            pass

    if release_dxf is not None:
        matched = _find_matching_stem_dwg(
            resolved_task_dir,
            release_dxf.stem,
            preferred_dir=release_dxf.parent,
        )
        if matched is not None:
            try:
                if matched.stat().st_size > 0:
                    return matched
            except OSError:
                pass

    raw_release_dxf = _report_path_value(report, "release_dxf")
    if isinstance(raw_release_dxf, str) and raw_release_dxf.strip():
        stem = Path(raw_release_dxf.replace("\\", "/")).stem
        matched = _find_matching_stem_dwg(resolved_task_dir, stem)
        if matched is not None:
            try:
                if matched.stat().st_size > 0:
                    return matched
            except OSError:
                pass

    candidates: list[Path] = []
    for candidate in sorted(resolved_task_dir.rglob("*")):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        if candidate.suffix.lower() != ".dwg":
            continue
        stem_lower = candidate.stem.lower()
        if "调试" in candidate.name or "正式候选" in candidate.name or "candidate" in stem_lower:
            continue
        try:
            resolved = candidate.resolve()
            if resolved.is_relative_to(resolved_task_dir) and resolved.stat().st_size > 0:
                candidates.append(resolved)
        except OSError:
            continue
    return candidates[0] if len(candidates) == 1 else None


def _has_verified_dwg_for_release_dxf(
    resolved_task_dir: Path,
    release_dxf: Path | None,
    report: dict[str, Any] | None,
    dwg_export: dict[str, Any] | None,
) -> bool:
    explicit_raw = _report_path_value(report, "release_dwg")
    explicit_dwg = resolve_task_artifact_path(explicit_raw, resolved_task_dir)
    if explicit_dwg is not None and explicit_dwg.suffix.lower() != ".dwg":
        explicit_dwg = None

    matching_stem_dwg: Path | None = None
    expected_stem: str | None = None
    if release_dxf is not None:
        expected_stem = release_dxf.stem
        matching_stem_dwg = _find_matching_stem_dwg(
            resolved_task_dir,
            release_dxf.stem,
            preferred_dir=release_dxf.parent,
        )
    else:
        raw_release_dxf = _report_path_value(report, "release_dxf")
        if isinstance(raw_release_dxf, str) and raw_release_dxf.strip():
            expected_stem = Path(raw_release_dxf.replace("\\", "/")).stem
            matching_stem_dwg = _find_matching_stem_dwg(resolved_task_dir, expected_stem)

    if dwg_export is not None:
        succeeded = bool(dwg_export.get("generated")) or bool(dwg_export.get("succeeded"))
        if not succeeded:
            return False
        candidate = explicit_dwg or matching_stem_dwg
        if candidate is None:
            return False
        try:
            return candidate.stat().st_size > 0
        except OSError:
            return False

    # Legacy pre-dwg_export task: require an existing matching-stem DWG (or explicit
    # report release_dwg) with size >= 4096 bytes.
    candidate = matching_stem_dwg or explicit_dwg
    if candidate is None:
        return False
    if expected_stem is not None and candidate.stem != expected_stem and candidate != explicit_dwg:
        return False
    try:
        return candidate.stat().st_size >= LEGACY_MIN_DWG_BYTES
    except OSError:
        return False


def _plan_task_compaction(
    task_dir: Path,
    *,
    remove_debug_dxf: bool = True,
    remove_release_dxf_when_dwg_ready: bool = True,
) -> _TaskCompactionPlan:
    if not task_dir.is_dir() or task_dir.is_symlink():
        return _TaskCompactionPlan(False, (), (), False)

    resolved_task_dir = task_dir.resolve()
    status_path = task_dir / TASK_STATUS_FILENAME
    status_data = _read_json(status_path) if status_path.exists() else None
    report_path = _find_task_report_path(task_dir)
    report = _read_json(report_path) if report_path is not None else None
    progress_path = task_dir / GENERATION_PROGRESS_FILENAME
    progress = _read_json(progress_path) if progress_path.exists() else None

    # Safety Guardrail #1: NEVER touch tasks whose status != "passed".
    if status_path.exists():
        if not isinstance(status_data, dict) or status_data.get("status") != "passed":
            return _TaskCompactionPlan(False, (), (), False)
        if report is not None and not bool(report.get("release_allowed")):
            return _TaskCompactionPlan(False, (), (), False)
    else:
        if report is None or not bool(report.get("release_allowed")):
            return _TaskCompactionPlan(False, (), (), False)

    if isinstance(progress, dict) and progress.get("status") not in {None, "passed"}:
        return _TaskCompactionPlan(False, (), (), False)

    report_release_dxf = resolve_task_artifact_path(
        _report_path_value(report, "release_dxf"),
        resolved_task_dir,
    )
    report_debug_dxf = resolve_task_artifact_path(
        _report_path_value(report, "debug_dxf"),
        resolved_task_dir,
    )

    debug_dxfs: list[Path] = []
    release_dxfs: list[Path] = []
    seen: set[Path] = set()
    for candidate in sorted(task_dir.rglob("*")):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        if candidate.suffix.lower() != ".dxf":
            continue
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if not resolved.is_relative_to(resolved_task_dir) or resolved in seen:
            continue
        seen.add(resolved)
        if is_candidate_dxf_path(resolved):
            continue
        if is_debug_dxf_path(resolved) or (
            report_debug_dxf is not None
            and resolved == report_debug_dxf
            and resolved != report_release_dxf
        ):
            debug_dxfs.append(resolved)
        else:
            release_dxfs.append(resolved)

    dwg_export = _extract_dwg_export(report, progress)
    targets: list[Path] = []
    if remove_debug_dxf:
        targets.extend(debug_dxfs)

    has_verified_dwg = False
    if release_dxfs:
        for release_dxf in release_dxfs:
            verified = _has_verified_dwg_for_release_dxf(
                resolved_task_dir,
                release_dxf,
                report,
                dwg_export,
            )
            if verified:
                has_verified_dwg = True
                if remove_release_dxf_when_dwg_ready:
                    targets.append(release_dxf)
    else:
        has_verified_dwg = _has_verified_dwg_for_release_dxf(
            resolved_task_dir,
            None,
            report,
            dwg_export,
        ) or (find_task_release_dwg(task_dir, report) is not None)

    return _TaskCompactionPlan(
        eligible=True,
        targets=tuple(targets),
        release_dxfs=tuple(release_dxfs),
        has_verified_dwg=has_verified_dwg,
    )


def compact_task_artifacts(
    task_dir: Path,
    *,
    remove_debug_dxf: bool = True,
    remove_release_dxf_when_dwg_ready: bool = True,
) -> TaskCompactionResult:
    """Safely remove disposable DXFs on a passed task while preserving DWG/reports."""
    plan = _plan_task_compaction(
        task_dir,
        remove_debug_dxf=remove_debug_dxf,
        remove_release_dxf_when_dwg_ready=remove_release_dxf_when_dwg_ready,
    )
    if not plan.eligible:
        return TaskCompactionResult(
            task_id=task_dir.name,
            eligible=False,
            compacted=False,
            storage_compacted=False,
            files_removed=0,
            bytes_freed=0,
            removed_files=(),
            skipped_files=(),
        )

    resolved_task_dir = task_dir.resolve()
    removed_files: list[str] = []
    skipped_files: list[str] = []
    bytes_freed = 0
    removed_paths: set[Path] = set()

    for target in plan.targets:
        rel = target.relative_to(resolved_task_dir).as_posix()
        try:
            size = target.stat().st_size
        except FileNotFoundError:
            continue
        except OSError:
            skipped_files.append(rel)
            continue
        try:
            target.unlink()
        except FileNotFoundError:
            continue
        except (PermissionError, OSError):
            skipped_files.append(rel)
            continue
        removed_paths.add(target)
        removed_files.append(rel)
        bytes_freed += size

    remaining_release_dxfs = [
        path for path in plan.release_dxfs if path not in removed_paths and path.is_file()
    ]
    storage_compacted = bool(plan.has_verified_dwg and not remaining_release_dxfs)

    return TaskCompactionResult(
        task_id=task_dir.name,
        eligible=True,
        compacted=bool(removed_files),
        storage_compacted=storage_compacted,
        files_removed=len(removed_files),
        bytes_freed=bytes_freed,
        removed_files=tuple(removed_files),
        skipped_files=tuple(skipped_files),
    )


def compact_existing_tasks(
    output_root: Path,
    *,
    exclude_task_ids: Collection[str] | None = None,
    remove_debug_dxf: bool = True,
    remove_release_dxf_when_dwg_ready: bool = True,
    task_lock: Callable[[str], AbstractContextManager[bool]] | None = None,
) -> StorageCompactionSummary:
    """Idempotently compact all eligible passed tasks below output_root."""
    if not output_root.is_dir():
        return StorageCompactionSummary(0, 0, 0, 0, 0)
    excluded = set(exclude_task_ids) if exclude_task_ids else set()
    tasks_scanned = 0
    tasks_compacted = 0
    files_removed = 0
    bytes_freed = 0
    skipped_files = 0
    for entry in sorted(output_root.iterdir(), key=lambda item: item.name):
        if not _is_task_dir(entry):
            continue
        tasks_scanned += 1
        if entry.name in excluded:
            continue
        if task_lock is not None:
            with task_lock(entry.name) as acquired:
                if not acquired:
                    continue
                result = compact_task_artifacts(
                    entry,
                    remove_debug_dxf=remove_debug_dxf,
                    remove_release_dxf_when_dwg_ready=remove_release_dxf_when_dwg_ready,
                )
        else:
            result = compact_task_artifacts(
                entry,
                remove_debug_dxf=remove_debug_dxf,
                remove_release_dxf_when_dwg_ready=remove_release_dxf_when_dwg_ready,
            )
        if result.files_removed > 0:
            tasks_compacted += 1
            files_removed += result.files_removed
            bytes_freed += result.bytes_freed
        skipped_files += len(result.skipped_files)
    return StorageCompactionSummary(
        tasks_scanned=tasks_scanned,
        tasks_compacted=tasks_compacted,
        files_removed=files_removed,
        bytes_freed=bytes_freed,
        skipped_files=skipped_files,
    )


def compute_storage_stats(
    output_root: Path,
    *,
    storage_mode: StorageMode,
    exclude_task_ids: Collection[str] | None = None,
) -> StorageStats:
    """Compute live disk usage and safely reclaimable bytes under output_root."""
    if not output_root.is_dir():
        return StorageStats(
            storage_mode=storage_mode,
            task_count=0,
            total_bytes=0,
            dxf_bytes=0,
            dwg_bytes=0,
            other_bytes=0,
            reclaimable_bytes=0,
            reclaimable_file_count=0,
        )
    excluded = set(exclude_task_ids) if exclude_task_ids else set()
    task_count = 0
    total_bytes = 0
    dxf_bytes = 0
    dwg_bytes = 0
    other_bytes = 0
    reclaimable_bytes = 0
    reclaimable_file_count = 0

    for entry in sorted(output_root.iterdir(), key=lambda item: item.name):
        if not _is_task_dir(entry):
            continue
        task_count += 1
        resolved_entry = entry.resolve()
        for item in entry.rglob("*"):
            if item.is_symlink() or not item.is_file():
                continue
            try:
                resolved_item = item.resolve()
                if not resolved_item.is_relative_to(resolved_entry):
                    continue
                size = resolved_item.stat().st_size
            except OSError:
                continue
            total_bytes += size
            suffix = resolved_item.suffix.lower()
            if suffix == ".dxf":
                dxf_bytes += size
            elif suffix == ".dwg":
                dwg_bytes += size
            else:
                other_bytes += size

        if entry.name in excluded:
            continue
        plan = _plan_task_compaction(entry)
        for target in plan.targets:
            try:
                reclaimable_bytes += target.stat().st_size
                reclaimable_file_count += 1
            except OSError:
                continue

    return StorageStats(
        storage_mode=storage_mode,
        task_count=task_count,
        total_bytes=total_bytes,
        dxf_bytes=dxf_bytes,
        dwg_bytes=dwg_bytes,
        other_bytes=other_bytes,
        reclaimable_bytes=reclaimable_bytes,
        reclaimable_file_count=reclaimable_file_count,
    )
