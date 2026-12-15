"""Local HTTP adapter for the parametric guide generator.

The UI deliberately talks to this thin layer instead of reproducing process
rules in TypeScript.  Every calculation and release decision remains owned by
the existing Python domain modules.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, wait as wait_futures
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import replace
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore, Event, Lock
import time
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from desktop.runtime_paths import (
    StorageMode,
    atomic_write_text,
    get_runtime_paths,
    get_storage_mode,
    is_desktop_mode,
    make_short_temp_path,
    read_settings,
    read_text_with_retry,
    replace_with_retry,
    resource_root,
    write_settings,
)
from .auth import (
    ALLOWED_LOCAL_ORIGINS,
    AuthenticatedUser,
    require_user,
    verify_desktop_shutdown_request,
    verify_local_csrf,
)
from .block_geometry import BlockGuideSection
from .dimension_layout import normalize_dimension_offsets
from .drawing_scene import parsed_values, preview_scene, scene_from_dxf
from .dual_guide_engine import DualGuideTemplateEngine
from .dual_guide_input import build_dual_guide_profile_from_input
from .dual_guide_release_audit import write_dimension_definition_point_audit
from .dwg_converter import (
    AUTOCAD_2007_DWG_VERSION,
    AUTOCAD_2007_FORMAT_LABEL,
    DwgConversionError,
    autocad_detection_payload,
    convert_release_dxf_to_autocad_2007_dwg_with_audit,
    dwg_conversion_available,
    find_autocad_core_console,
)
from .dxf_writer import build_dxf_document
from .generation_progress import (
    FILENAME as PROGRESS_FILENAME,
    emit,
    fail,
    progress_context,
    read_progress,
)
from .geometry import TileSection
from .global_rules import (
    CENTER_TRANSITION_RADIUS,
    DEFAULT_WHEEL_RADIUS,
    SECTION_OPENING_RATIO,
)
from .groove_profile import determine_groove_profile, normalize_shape
from .guide_design_input import (
    build_single_guide_profile_from_input,
    machine_template_rules,
)
from .machine_config import MachineConfig, load_machine_config
from .output_naming import build_profile_output_stem
from .preview import write_block_png_preview, write_png_preview
from .release_entity_audit import release_geometry_digest
from .spec_parser import parse_company_bread_spec, parse_company_tile_spec
from . import validation_report as _validation_report
from .validation_report import (
    WORKFLOW_STEPS,
    validation_failure_message,
    write_validation_report_json,
)
from .validator import validate_tile_section
from .web_task_repository import (
    StoredWebTask,
    WebTaskRepository,
    compact_existing_tasks,
    compact_task_artifacts,
    compute_storage_stats,
    find_task_release_dwg,
    resolve_task_artifact_path,
)


PROJECT_ROOT = resource_root()
TEMPLATE_ROOT = PROJECT_ROOT / "templates"
_INITIAL_WEB_OUTPUT_ROOT = get_runtime_paths(create=False, migrate=False).tasks
WEB_OUTPUT_ROOT = _INITIAL_WEB_OUTPUT_ROOT
GENERATION_SUBPROCESS_TIMEOUT_SECONDS = 180
_DEFAULT_SUBPROCESS_RUN = subprocess.run
_DEFAULT_DWG_CONVERSION_AVAILABLE = dwg_conversion_available
_GENERATION_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cad-generator")
_ACTIVE_JOBS: set[tuple[str, str]] = set()
_JOB_CANCEL_EVENTS: dict[tuple[str, str], Event] = {}
_JOB_FUTURES: dict[tuple[str, str], Future[Any]] = {}
_JOBS_LOCK = Lock()
_ACTIVE_LAYOUT_UPDATES: set[tuple[str, str]] = set()
_LAYOUT_UPDATE_LOCKS: dict[tuple[str, str], Lock] = {}
_LAYOUT_UPDATE_LOCK_REFS: dict[tuple[str, str], int] = {}
_PREVIEW_WRITE_LOCK = Lock()
_CURRENT_CANCEL_EVENT: ContextVar[Event | None] = ContextVar(
    "cad_generation_cancel_event",
    default=None,
)
# One executing task and up to eight pending immutable drafts.
_JOB_CAPACITY = 9
_JOB_SLOTS: dict[str, BoundedSemaphore] = {}

_DUAL_CHECK_LABELS: dict[str, str] = {
    "debug_generated": "未生成调试 DXF",
    "release_generated": "未生成正式 DXF",
    "both_sections_updated": "双导轨两节截面未全部更新",
    "synchronized_parameters": "左右两节导轨参数不同步",
    "section_1.slot_width == section_2.slot_width": "左右导轨槽宽不一致",
    "section_1.guide_thickness == section_2.guide_thickness": "左右导轨厚度不一致",
    "section_1.relief == section_2.relief": "左右导轨避空不一致",
    "section_1.slot_depth == section_2.slot_depth": "左右导轨型腔基准高不一致",
    "section_1.profile_type == section_2.profile_type": "左右导轨型腔类型不一致",
    "section_1_profile == section_2_profile": "左右导轨截面轮廓不一致",
    "release_hides_unqualified_product_thickness": "正式图残留未标注的磨前产品厚度",
    "side_view_dimensions_bound_to_r80_wheel_crowns": "侧视砂轮尺寸未绑定砂轮顶点",
    "r80_radius_dimensions_bound_to_wheel_crowns": "侧视砂轮半径标注未绑定砂轮圆弧",
    "side_cavity_projection_matches_pre_grinding_shape": "侧视型腔投影线数量与磨前形态不符",
    "no_legacy_4p29_dimension": "正式图残留历史 4.29 标注",
    "no_unexplained_1p80_dimension": "正式图残留未解释的 1.80 标注",
    "release_side_dimensions_match_report": "侧视标注与报告推导值不一致",
    "wheel_notches_match_actual_cavity_geometry": "砂轮缺口与真实型腔几何不匹配",
    "lower_wheel_notch_opening <= product_length * 0.6": "下砂轮料腔缺口开口超过产品长度 60% 上限",
    "lower_cavity_notch_opening_less_than_product_length": "下砂轮料腔缺口开口不小于产品长度",
    "upper_wheel_notch_opening <= product_length * 0.6": "上砂轮料腔缺口开口超过产品长度 60% 上限",
    "upper_cavity_notch_opening_less_than_product_length": "上砂轮料腔缺口开口不小于产品长度",
    "fixed_590_not_parameterized": "双导轨固定总长与模板配置不一致",
    "fixed_27_height": "导轨外高与固定值 27.00 mm 不一致",
    "fixed_40_width": "双导轨外宽与固定值 40.00 mm 不一致",
    "input_rule_valid": "输入工艺规则校验未通过",
    "SIDE_DERIVED_release_lines_are_continuous": "正式图侧视派生线型检查未通过",
    "section_contours_are_closed": "截面轮廓未严格闭合",
    "all_release_dimensions_bound_to_geometry": "存在未绑定真实几何的尺寸标注",
    "all_required_dimension_roles_pass": "关键尺寸角色审计未通过",
}

_SINGLE_CHECK_LABELS: dict[str, str] = {
    "dxf_audit": "DXF 结构完整性检查未通过",
    "machine_config": "机台模板配置检查未通过",
    "release_layers": "正式图存在非法或调试图层",
    "section_display_styles": "截面图元颜色或中心线线型不符合规范",
    "formula_text_absent": "正式图残留公式文本",
    "old_parametric_geometry_absent": "正式图残留旧模板参数化槽口几何",
    "block_to_tile_main_arc_sweeps": "主圆弧包角异常（非有效短弧）",
    "relief_topology": "截面六圆弧避空拓扑检查未通过",
    "four_relief_arcs_are_outer": "四处侧部避空圆弧方向或位置异常",
    "section_contour_closure": "截面轮廓未严格闭合",
    "lower_wheel_notch_safety": "下砂轮缺口安全开口检查未通过",
    "upper_wheel_notch_safety": "上砂轮缺口安全开口检查未通过",
    "required_dimension_roles": "正式图缺少必需的工艺尺寸标注",
    "release_candidate_exists": "正式候选 DXF 文件不存在",
}


class _TaskCancelledError(RuntimeError):
    """Internal signal raised when an operator cancels a running job."""


class DimensionOffsetInput(BaseModel):
    """CAD-coordinate annotation offset override (dx right+, dy UP+, mm)."""

    dim_key: str = Field(min_length=1, max_length=256)
    handle: str | None = Field(default=None, max_length=64)
    role: str | None = Field(default=None, max_length=128)
    dx: float = 0.0
    dy: float = 0.0


class DesignInput(BaseModel):
    """Canonical explicit dual-spec input passed from the UI."""

    machine_type: str
    guide_rail_type: str
    wheel_sequence: list[str]
    first_wheel_side: str
    template_coordinate_system: str
    finished_spec: str
    pre_grinding_spec: str
    product_shape_after: str
    product_shape_before: str
    tolerance: dict[str, float | None] = Field(default_factory=dict)
    relief: str = "4-1"
    single_side_or_high_requirement: bool = False
    high_symmetry_requirement: bool = False
    large_tile_clearance: bool = False
    wheel_radius: float = Field(default=DEFAULT_WHEEL_RADIUS, gt=0.0)
    dimension_offsets: list[DimensionOffsetInput] | None = None


class GenerationRequest(BaseModel):
    design: DesignInput


class DimensionLayoutUpdateRequest(BaseModel):
    dimension_offsets: list[DimensionOffsetInput] = Field(default_factory=list)


class BulkDeleteRequest(BaseModel):
    task_ids: list[str] = Field(min_length=1, max_length=500)


class OpenTaskFileRequest(BaseModel):
    relative_path: str = Field(min_length=1, max_length=2048)


class DesktopSettingsUpdate(BaseModel):
    autocad_core_console: str | None = Field(default=None, max_length=4096)
    storage_mode: StorageMode | None = None


def _web_output_root(*, create: bool = False) -> Path:
    if WEB_OUTPUT_ROOT != _INITIAL_WEB_OUTPUT_ROOT:
        if create:
            WEB_OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
        return WEB_OUTPUT_ROOT
    return get_runtime_paths(create=create, migrate=create).tasks


def _ensure_generation_worker() -> Any:
    global _GENERATION_WORKER
    if isinstance(_GENERATION_WORKER, ThreadPoolExecutor) and getattr(
        _GENERATION_WORKER, "_shutdown", False
    ):
        _GENERATION_WORKER = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="cad-generator",
        )
    return _GENERATION_WORKER


def _shutdown_generation_worker() -> None:
    with _JOBS_LOCK:
        for cancel_event in _JOB_CANCEL_EVENTS.values():
            cancel_event.set()
    worker = _GENERATION_WORKER
    if hasattr(worker, "shutdown"):
        try:
            worker.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            worker.shutdown(wait=False)


def _active_task_ids_for_root(output_root: Path) -> set[str]:
    resolved_root = str(output_root.resolve())
    with _JOBS_LOCK:
        active = _ACTIVE_JOBS | _ACTIVE_LAYOUT_UPDATES
        return {task_id for root_key, task_id in active if root_key == resolved_root}


@contextmanager
def _task_mutation_lock(
    output_root: Path,
    task_id: str,
    *,
    blocking: bool = True,
) -> Iterator[bool]:
    """Serialize layout update, deletion, and compaction for one task without leaking locks."""
    key = (str(output_root.resolve()), task_id)
    with _JOBS_LOCK:
        task_lock = _LAYOUT_UPDATE_LOCKS.setdefault(key, Lock())
        _LAYOUT_UPDATE_LOCK_REFS[key] = _LAYOUT_UPDATE_LOCK_REFS.get(key, 0) + 1
    acquired = False
    try:
        acquired = task_lock.acquire(blocking=blocking)
        yield acquired
    finally:
        if acquired:
            task_lock.release()
        with _JOBS_LOCK:
            remaining = _LAYOUT_UPDATE_LOCK_REFS.get(key, 1) - 1
            if remaining <= 0:
                _LAYOUT_UPDATE_LOCK_REFS.pop(key, None)
                if (
                    _LAYOUT_UPDATE_LOCKS.get(key) is task_lock
                    and key not in _ACTIVE_JOBS
                    and key not in _ACTIVE_LAYOUT_UPDATES
                ):
                    _LAYOUT_UPDATE_LOCKS.pop(key, None)
            else:
                _LAYOUT_UPDATE_LOCK_REFS[key] = remaining


def _prune_task_locks(output_root: Path, task_ids: Iterable[str]) -> None:
    root_key = str(output_root.resolve())
    with _JOBS_LOCK:
        for task_id in task_ids:
            key = (root_key, task_id)
            if (
                key not in _ACTIVE_JOBS
                and key not in _ACTIVE_LAYOUT_UPDATES
                and _LAYOUT_UPDATE_LOCK_REFS.get(key, 0) <= 0
            ):
                _LAYOUT_UPDATE_LOCKS.pop(key, None)


def _is_storage_compacted(
    release_permitted: bool,
    files: dict[str, dict[str, Any]],
) -> bool:
    return bool(release_permitted and "release_dwg" in files and "release_dxf" not in files)


def _persist_progress_result(
    task_dir: Path,
    result: dict[str, Any],
    *,
    scene: dict[str, Any] | None = None,
) -> None:
    payload = read_progress(task_dir)
    if not isinstance(payload, dict):
        return
    updated = {**payload, "result": result}
    if scene is not None:
        updated["scene"] = scene
    try:
        atomic_write_text(
            task_dir / PROGRESS_FILENAME,
            json.dumps(updated, ensure_ascii=False, indent=2),
        )
    except OSError:
        pass


def _serialize_design_input(design: DesignInput) -> dict[str, Any]:
    payload = design.model_dump()
    normalized = normalize_dimension_offsets(design.dimension_offsets)
    payload["dimension_offsets"] = normalized or None
    return payload


def _atomic_copy_file(source: Path, destination: Path) -> None:
    """Copy one staged file into destination and atomically replace it using a short temp name."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = make_short_temp_path(destination)
    try:
        shutil.copy2(source, temporary)
        replace_with_retry(temporary, destination)
    except BaseException:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _rollback_promoted_artifacts(
    promoted: list[Path],
    backups: dict[Path, Path | None],
) -> None:
    for target in reversed(promoted):
        backup_path = backups.get(target)
        try:
            if backup_path is not None and backup_path.is_file():
                _atomic_copy_file(backup_path, target)
            else:
                target.unlink(missing_ok=True)
        except OSError:
            pass


def _promote_layout_artifacts_transactionally(
    *,
    stage_root: Path,
    operations: list[tuple[str, Path, Any]],
) -> None:
    """Promote staged layout artifacts with DWG-first locking and clean rollback on failure."""
    backup_dir = stage_root / "_rollback_backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    backups: dict[Path, Path | None] = {}
    for index, (_kind, target, _payload) in enumerate(operations):
        if target in backups:
            continue
        if target.is_file():
            backup_path = backup_dir / f"bak_{index}{target.suffix}"
            shutil.copy2(target, backup_path)
            backups[target] = backup_path
        else:
            backups[target] = None

    promoted: list[Path] = []
    for kind, target, payload in operations:
        try:
            if kind in {"dwg", "file"}:
                _atomic_copy_file(payload, target)
            elif kind == "retire_dwg":
                target.unlink()
            else:
                atomic_write_text(target, payload)
            promoted.append(target)
        except PermissionError as error:
            _rollback_promoted_artifacts(promoted, backups)
            if kind in {"dwg", "retire_dwg"}:
                raise HTTPException(
                    status_code=409,
                    detail="正式 DWG 文件正被 AutoCAD 或其他程序占用，请关闭图纸后重试。",
                ) from error
            raise HTTPException(
                status_code=409,
                detail="正式图纸文件正被 AutoCAD 或其他程序占用，请关闭图纸后重试。",
            ) from error
        except Exception:
            _rollback_promoted_artifacts(promoted, backups)
            raise


@asynccontextmanager
async def _application_lifespan(_application: FastAPI):
    _ensure_generation_worker()
    recover_interrupted_jobs()
    if get_storage_mode() == "compact":
        try:
            output_root = _web_output_root(create=True)
            compact_existing_tasks(
                output_root,
                exclude_task_ids=_active_task_ids_for_root(output_root),
                task_lock=lambda tid: _task_mutation_lock(output_root, tid, blocking=False),
            )
        except OSError:
            pass
    try:
        yield
    finally:
        _shutdown_generation_worker()


app = FastAPI(title="Forming Grinder Guide CAD API", version="1.0.0", lifespan=_application_lifespan)


@app.middleware("http")
async def _csrf_guard_middleware(request: Request, call_next):
    try:
        verify_local_csrf(request)
    except HTTPException as error:
        return JSONResponse(status_code=error.status_code, content={"detail": error.detail})
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(ALLOWED_LOCAL_ORIGINS),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type", "X-CAD-Shutdown-Token"],
)


def recover_interrupted_jobs() -> None:
    """A previous server cannot still own an in-process queued worker."""
    repository = WebTaskRepository(_web_output_root(create=True))
    interrupted_message = "生成服务已重启，任务已中断；输入已保留，可重新生成。"
    for record in repository.list():
        if record.status != "running":
            continue
        key = (str(record.task_dir.parent.resolve()), record.task_id)
        with _JOBS_LOCK:
            active = key in _ACTIVE_JOBS
        if active:
            continue
        payload = read_progress(record.task_dir)
        if payload is not None and payload.get("status") == "passed":
            report = record.report or {}
            release_candidate = _resolve_report_artifact_path(
                report.get("paths", {}).get("release_dxf"),
                record.task_dir.resolve(),
            ) or find_task_release_dwg(record.task_dir, report)
            if bool(report.get("release_allowed")) and release_candidate is not None:
                repository.finish(record.task_dir, status="passed")
                continue
        if payload is not None and payload.get("status") == "failed":
            error_message = str(
                payload.get("error") or payload.get("message") or interrupted_message
            )
            repository.finish(record.task_dir, status="failed", error=error_message)
            continue
        if payload is not None:
            with progress_context(record.task_dir):
                fail(interrupted_message)
        repository.finish(record.task_dir, status="failed", error=interrupted_message)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post(
    "/api/desktop/shutdown",
    include_in_schema=False,
    dependencies=[Depends(verify_desktop_shutdown_request)],
)
def desktop_shutdown() -> dict[str, str]:
    callback = getattr(app.state, "request_desktop_shutdown", None)
    if callback is None:
        raise HTTPException(status_code=409, detail="当前不是受管桌面 sidecar。")
    callback()
    return {"status": "stopping"}


@app.get("/api/auth/me")
def current_user(user: AuthenticatedUser = Depends(require_user)) -> dict[str, str]:
    return {"username": user.username, "role": user.role}


@app.get("/api/machines", dependencies=[Depends(require_user)])
def list_machines() -> list[dict[str, Any]]:
    """Expose template-derived machine metadata without making it editable."""
    machines: list[dict[str, Any]] = []
    for config_path in sorted(TEMPLATE_ROOT.glob("*/config.yaml")):
        machine = load_machine_config(config_path.parent.name)
        machines.append(_machine_payload(machine))
    return machines


@app.get("/api/settings", dependencies=[Depends(require_user)])
def get_desktop_settings() -> dict[str, Any]:
    settings = read_settings()
    storage_mode = get_storage_mode(settings=settings)
    output_root = _web_output_root(create=False)
    storage_stats = compute_storage_stats(
        output_root,
        storage_mode=storage_mode,
        exclude_task_ids=_active_task_ids_for_root(output_root),
    ).as_dict()
    return {
        "autocad_core_console": settings.get("autocad_core_console"),
        "autocad": autocad_detection_payload(),
        "app_data_root": str(get_runtime_paths(create=False, migrate=False).app_data_root),
        "storage_mode": storage_mode,
        "storage_stats": storage_stats,
    }


@app.get("/api/settings/storage", dependencies=[Depends(require_user)])
def get_storage_settings() -> dict[str, Any]:
    storage_mode = get_storage_mode()
    output_root = _web_output_root(create=False)
    return compute_storage_stats(
        output_root,
        storage_mode=storage_mode,
        exclude_task_ids=_active_task_ids_for_root(output_root),
    ).as_dict()


@app.put("/api/settings", dependencies=[Depends(require_user)])
def update_desktop_settings(update: DesktopSettingsUpdate) -> dict[str, Any]:
    settings = read_settings()
    if "autocad_core_console" in update.model_fields_set:
        value = update.autocad_core_console.strip() if update.autocad_core_console else None
        if value:
            candidate = Path(value).expanduser()
            expected_name = "AcCoreConsole.exe" if sys.platform == "win32" else "AcCoreConsole"
            is_executable = sys.platform == "win32" or os.access(candidate, os.X_OK)
            if (
                not candidate.is_file()
                or candidate.name.lower() != expected_name.lower()
                or not is_executable
            ):
                raise HTTPException(status_code=422, detail="请选择有效的 AcCoreConsole 可执行文件。")
            settings["autocad_core_console"] = value
        else:
            settings.pop("autocad_core_console", None)
    if "storage_mode" in update.model_fields_set:
        if update.storage_mode is None:
            settings.pop("storage_mode", None)
        else:
            settings["storage_mode"] = update.storage_mode
    write_settings(settings)
    return get_desktop_settings()


@app.post("/api/settings/cleanup-storage", dependencies=[Depends(require_user)])
def cleanup_storage() -> dict[str, Any]:
    output_root = _web_output_root(create=False)
    active_ids = _active_task_ids_for_root(output_root)
    summary = compact_existing_tasks(
        output_root,
        exclude_task_ids=active_ids,
        task_lock=lambda tid: _task_mutation_lock(output_root, tid, blocking=False),
    )
    storage_mode = get_storage_mode()
    stats = compute_storage_stats(
        output_root,
        storage_mode=storage_mode,
        exclude_task_ids=_active_task_ids_for_root(output_root),
    ).as_dict()
    return {
        "tasks_scanned": summary.tasks_scanned,
        "tasks_compacted": summary.tasks_compacted,
        "files_removed": summary.files_removed,
        "bytes_freed": summary.bytes_freed,
        "storage_stats": stats,
    }


@app.post("/api/designs/validate", dependencies=[Depends(require_user)])
def validate_design(design: DesignInput, include_scene: bool = True) -> dict[str, Any]:
    """Parse and calculate a design without writing any DXF artifacts."""
    machine = _load_matching_machine(design)
    normalized_offsets = normalize_dimension_offsets(design.dimension_offsets)
    try:
        finished, preform, profile, decision = _build_profile_for_design(design, machine)
        scene = (
            preview_scene(
                profile,
                machine,
                dimension_offsets=normalized_offsets or None,
            )
            if include_scene
            else None
        )
    except (TypeError, ValueError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    guide = profile.guide_spec
    return {
        "machine": _machine_payload(machine),
        "decision": decision,
        "derived": {
            "slot_width": guide.guide_slot_width,
            "slot_width_tolerance": guide.slot_width_tolerance,
            "slot_width_raw": guide.guide_slot_width_raw,
            "guide_thickness": guide.guide_thickness,
            "thickness_clearance_mid": guide.thickness_clearance_mid_value,
            "center_opening": guide.center_opening,
            "opening_max": machine.section_center_opening,
            "relief_count": int(guide.relief.relief_count),
            "relief_diameter": guide.relief.relief_size,
            "relief_radius": guide.relief.relief_size / 2,
            "center_transition_radius": CENTER_TRANSITION_RADIUS,
            "center_transition_count": 2,
            "relief_label": guide.relief.relief_label,
            "outer_width": guide.outer_width,
            "outer_height": guide.outer_height,
        },
        "scene": scene,
        "parsed": {"finished": parsed_values(finished), "preform": parsed_values(preform)},
        "release_ready": False,
        "message": "参数解析与计算成功；正式 release 仍需通过完整 DXF 校验。",
    }


_DEFAULT_VALIDATE_DESIGN = validate_design


def _validate_design_for_generation(design: DesignInput) -> dict[str, Any]:
    """Validate inputs without building & discarding a throwaway preview DXF."""
    if validate_design is _DEFAULT_VALIDATE_DESIGN:
        return validate_design(design, include_scene=False)
    return validate_design(design)


@app.post("/api/designs/generate")
def generate_design_endpoint(
    request: GenerationRequest,
    user: AuthenticatedUser = Depends(require_user),
) -> dict[str, Any]:
    return generate_design(request, user)


@app.post("/api/designs/jobs", status_code=202)
def create_generation_job(
    request: GenerationRequest,
    user: AuthenticatedUser = Depends(require_user),
) -> dict[str, str]:
    """Copy the validated draft into one history task before queueing."""
    output_root = _web_output_root(create=True).resolve()
    with _JOBS_LOCK:
        slots = _JOB_SLOTS.setdefault(str(output_root), BoundedSemaphore(_JOB_CAPACITY))
    if not slots.acquire(blocking=False):
        raise HTTPException(status_code=503, detail="生成队列已满，请等待已有任务完成。")
    initialized = None
    key = None
    try:
        snapshot = GenerationRequest(design=DesignInput(**request.design.model_dump()))
        _validate_design_for_generation(snapshot.design)
        initialized = _initialize_task(snapshot.design, user, output_root=output_root)
        task_id, task_dir, _ = initialized
        key = (str(task_dir.parent.resolve()), task_id)
        cancel_event = Event()
        with _JOBS_LOCK:
            _ACTIVE_JOBS.add(key)
            _JOB_CANCEL_EVENTS[key] = cancel_event
        with progress_context(task_dir):
            emit("queued")
        worker = _ensure_generation_worker()
        future = worker.submit(_run_generation_job, snapshot, user, initialized, key, slots, cancel_event)
        with _JOBS_LOCK:
            _JOB_FUTURES[key] = future
        return {"task_id": task_id}
    except Exception as error:
        if key is not None:
            with _JOBS_LOCK:
                _ACTIVE_JOBS.discard(key)
                _JOB_CANCEL_EVENTS.pop(key, None)
                _JOB_FUTURES.pop(key, None)
        try:
            if initialized is not None:
                message = f"生成任务启动失败：{error}"
                with progress_context(initialized[1]):
                    fail(message)
                WebTaskRepository(initialized[1].parent).finish(
                    initialized[1],
                    status="failed",
                    error=message,
                )
        finally:
            slots.release()
        if isinstance(error, HTTPException):
            raise
        raise HTTPException(status_code=503, detail="生成任务无法启动，请稍后重试。") from error


def _run_generation_job(
    request: GenerationRequest,
    user: AuthenticatedUser,
    initialized: tuple[str, Path, Path],
    key: tuple[str, str],
    slots: BoundedSemaphore,
    cancel_event: Event | None = None,
) -> None:
    task_id, task_dir, _ = initialized
    cancel_token = _CURRENT_CANCEL_EVENT.set(cancel_event)
    try:
        with progress_context(task_dir):
            if cancel_event is not None and cancel_event.is_set():
                message = "任务已取消。"
                fail(message, result={"task_id": task_id, "ok": False, "release_allowed": False, "stderr": message})
                WebTaskRepository(task_dir.parent).finish(task_dir, status="failed", error=message)
                return
            emit("preparing")
            try:
                result = {
                    **generate_design(request, user, initialized_task=initialized),
                    "task_id": task_id,
                }
                if cancel_event is not None and cancel_event.is_set():
                    raise _TaskCancelledError("任务已取消。")
                if result.get("ok") and result.get("release_allowed"):
                    report = result.get("report") or {}
                    paths = report.get("paths", {})
                    release_path = _resolve_report_artifact_path(
                        paths.get("release_dxf"),
                        task_dir.resolve(),
                    )
                    if release_path is None:
                        raise ValueError("通过校验的正式图纸不存在。")
                    audit_by_handle = _build_dimension_audit_by_handle(report, task_dir)
                    scene = scene_from_dxf(
                        release_path,
                        _load_matching_machine(request.design),
                        source="release_dxf",
                        audit_by_handle=audit_by_handle,
                    )
                    result.setdefault("audit_summary", _build_audit_summary(report))
                    result.setdefault("dwg_export", report.get("dwg_export"))
                    result.setdefault(
                        "storage_compacted",
                        _is_storage_compacted(True, result.get("files") or {}),
                    )
                    emit("complete", scene=scene, result=result, complete=True)
                    # Only mark the task passed (can_delete=True) AFTER scene extraction
                    # and progress persistence are fully finished.
                    WebTaskRepository(task_dir.parent).finish(task_dir, status="passed")
                    if get_storage_mode() == "compact":
                        compaction = compact_task_artifacts(task_dir)
                        refreshed_files = _task_file_payload(
                            task_id,
                            task_dir,
                            report,
                            user=user,
                            allow_release=True,
                        )
                        storage_compacted = _is_storage_compacted(True, refreshed_files)
                        if (
                            compaction.files_removed > 0
                            or storage_compacted != bool(result.get("storage_compacted"))
                        ):
                            result = {
                                **result,
                                "files": refreshed_files,
                                "storage_compacted": storage_compacted,
                            }
                            _persist_progress_result(task_dir, result)
                else:
                    message = result.get("stderr") or "生成校验未通过。"
                    result = {**result, "ok": False, "release_allowed": False, "stderr": message}
                    fail(message, result=result)
                    WebTaskRepository(task_dir.parent).finish(task_dir, status="failed", error=message)
            except _TaskCancelledError as error:
                message = str(error) or "任务已取消。"
                diagnostic_result = _build_job_failure_result(
                    task_id,
                    task_dir,
                    message,
                    user=user,
                )
                fail(message, result=diagnostic_result)
                WebTaskRepository(task_dir.parent).finish(task_dir, status="failed", error=message)
            except Exception as error:
                raw_message = str(error.detail) if isinstance(error, HTTPException) else str(error)
                message = raw_message or f"生成任务失败（{type(error).__name__}）。"
                diagnostic_result = _build_job_failure_result(
                    task_id,
                    task_dir,
                    message,
                    user=user,
                )
                fail(message, result=diagnostic_result)
                WebTaskRepository(task_dir.parent).finish(task_dir, status="failed", error=message)
    finally:
        _CURRENT_CANCEL_EVENT.reset(cancel_token)
        with _JOBS_LOCK:
            _ACTIVE_JOBS.discard(key)
            _JOB_CANCEL_EVENTS.pop(key, None)
            _JOB_FUTURES.pop(key, None)
        slots.release()


def _build_job_failure_result(
    task_id: str,
    task_dir: Path,
    message: str,
    *,
    user: AuthenticatedUser | None = None,
) -> dict[str, Any]:
    failure_report = _read_latest_task_report(task_dir)
    if failure_report is not None and failure_report.get("release_allowed") is False:
        message = _format_validation_failure_message(failure_report, message)
    files = _diagnostic_failure_files(task_id, task_dir, failure_report, user=user)
    return {
        "task_id": task_id,
        "ok": False,
        "release_allowed": False,
        "stderr": message,
        "files": files,
        "preview": _task_preview_payload(task_id, task_dir, failure_report or {}),
        "audit_summary": _build_audit_summary(failure_report) if failure_report is not None else None,
        "dwg_export": failure_report.get("dwg_export") if failure_report is not None else None,
    }


@app.post("/api/tasks/{task_id}/cancel")
def cancel_generation_task(
    task_id: str,
    user: AuthenticatedUser = Depends(require_user),
) -> dict[str, Any]:
    """Best-effort cancellation for a queued, running, or stale task."""
    repository = WebTaskRepository(_web_output_root())
    record = repository.get(task_id)
    if record is None:
        raise HTTPException(status_code=404, detail="任务不存在。")
    if record.status != "running":
        return {
            "task_id": task_id,
            "status": record.status,
            "cancelled": False,
            "message": "任务已结束，无需取消。",
        }
    root_key = str(record.task_dir.parent.resolve())
    key = (root_key, task_id)
    with _JOBS_LOCK:
        cancel_event = _JOB_CANCEL_EVENTS.get(key)
        future = _JOB_FUTURES.get(key)
        slots = _JOB_SLOTS.get(root_key)
        active = key in _ACTIVE_JOBS
    if cancel_event is not None:
        cancel_event.set()
    if future is not None and future.cancel():
        message = "任务已取消。"
        with _JOBS_LOCK:
            _ACTIVE_JOBS.discard(key)
            _JOB_CANCEL_EVENTS.pop(key, None)
            _JOB_FUTURES.pop(key, None)
        if slots is not None:
            try:
                slots.release()
            except ValueError:
                pass
        with progress_context(record.task_dir):
            fail(
                message,
                result={
                    "task_id": task_id,
                    "ok": False,
                    "release_allowed": False,
                    "stderr": message,
                },
            )
        repository.finish(record.task_dir, status="failed", error=message)
        return {
            "task_id": task_id,
            "status": "failed",
            "cancelled": True,
            "message": "已取消排队中的生成任务。",
        }
    if active:
        return {
            "task_id": task_id,
            "status": "cancelling",
            "cancelled": True,
            "message": "已请求取消正在执行的任务。",
        }
    message = "任务已取消。"
    if read_progress(record.task_dir) is not None:
        with progress_context(record.task_dir):
            fail(message)
    repository.finish(record.task_dir, status="failed", error=message)
    return {
        "task_id": task_id,
        "status": "failed",
        "cancelled": True,
        "message": "已取消中断的任务。",
    }


@app.get("/api/tasks/{task_id}/progress")
def get_generation_progress(
    task_id: str,
    user: AuthenticatedUser = Depends(require_user),
) -> dict[str, Any]:
    repository = WebTaskRepository(_web_output_root())
    record = repository.get(task_id)
    if record is None:
        raise HTTPException(status_code=404, detail="任务不存在。")
    payload = read_progress(record.task_dir)
    if payload is None:
        raise HTTPException(status_code=404, detail="该历史任务没有逐步生成记录。")
    key = (str(record.task_dir.parent.resolve()), task_id)
    with _JOBS_LOCK:
        active = key in _ACTIVE_JOBS
        future = _JOB_FUTURES.get(key)
    if payload.get("status") == "passed" and active and future is not None:
        wait_futures([future], timeout=2.0)
        payload = read_progress(record.task_dir) or payload
        record = repository.get(task_id) or record
        with _JOBS_LOCK:
            active = key in _ACTIVE_JOBS
    if payload.get("status") == "running" and not active:
        message = "生成服务已重启，任务已中断；输入已保留，可重新生成。"
        with progress_context(record.task_dir):
            fail(message)
        repository.finish(record.task_dir, status="failed", error=message)
        payload = read_progress(record.task_dir) or payload
    if (
        payload.get("status") == "passed"
        and record.status == "passed"
        and isinstance(payload.get("result"), dict)
    ):
        result_payload = dict(payload["result"])
        report_for_files = record.report or result_payload.get("report")
        if isinstance(report_for_files, dict) and report_for_files:
            release_permitted = bool(report_for_files.get("release_allowed"))
            refreshed_files = _task_file_payload(
                task_id,
                record.task_dir,
                report_for_files,
                user=user,
                allow_release=release_permitted,
            )
            result_payload["files"] = refreshed_files
            result_payload["storage_compacted"] = _is_storage_compacted(
                release_permitted,
                refreshed_files,
            )
        else:
            existing_files = (
                result_payload.get("files")
                if isinstance(result_payload.get("files"), dict)
                else {}
            )
            result_payload.setdefault(
                "storage_compacted",
                _is_storage_compacted(
                    bool(result_payload.get("release_allowed")),
                    existing_files,
                ),
            )
        payload = {**payload, "result": result_payload}
    return payload


@app.get("/api/tasks")
def list_tasks(
    limit: int = 100,
    user: AuthenticatedUser = Depends(require_user),
) -> dict[str, Any]:
    """List persisted Web tasks and report-derived dashboard metrics."""
    if not 1 <= limit <= 500:
        raise HTTPException(status_code=422, detail="历史任务数量必须在 1 到 500 之间。")
    retention_days = _task_retention_days()
    output_root = _web_output_root()
    repository = WebTaskRepository(output_root)
    if retention_days > 0:
        records, deleted_ids = repository.prune_expired(
            retention_days,
            exclude_task_ids=_active_task_ids_for_root(output_root),
        )
        _prune_task_locks(output_root, deleted_ids)
    else:
        records = repository.list()
    return {
        "items": [_task_summary_payload(record, user) for record in records[:limit]],
        "metrics": _task_metrics(records),
        "retention_days": retention_days,
    }


@app.get("/api/tasks/{task_id}")
def get_task(
    task_id: str,
    user: AuthenticatedUser = Depends(require_user),
) -> dict[str, Any]:
    """Return an input snapshot, report summary, preview, and authorized files."""
    record = WebTaskRepository(_web_output_root()).get(task_id)
    if record is None:
        raise HTTPException(status_code=404, detail="任务不存在。")
    summary = _task_summary_payload(record, user)
    report = record.report or {}
    return {
        **summary,
        "input": record.design,
        "audit": _normalized_task_audit(report),
        "audit_summary": _build_audit_summary(report) if record.report is not None else None,
        "dwg_export": report.get("dwg_export"),
    }


@app.delete("/api/tasks/{task_id}")
def delete_task(
    task_id: str,
    user: AuthenticatedUser = Depends(require_user),
) -> dict[str, str]:
    """Delete one completed local task."""
    output_root = _web_output_root()
    repository = WebTaskRepository(output_root)
    record = repository.get(task_id)
    if record is None:
        raise HTTPException(status_code=404, detail="任务不存在。")
    if record.status == "running":
        raise HTTPException(status_code=409, detail="执行中的任务不能删除。")
    key = (str(output_root.resolve()), task_id)
    with _task_mutation_lock(output_root, task_id, blocking=False) as acquired:
        if not acquired:
            raise HTTPException(status_code=409, detail="任务正在更新标注位置，请稍后再删除。")
        with _JOBS_LOCK:
            if key in _ACTIVE_JOBS or key in _ACTIVE_LAYOUT_UPDATES:
                raise HTTPException(status_code=409, detail="执行中的任务不能删除。")
        record = repository.get(task_id)
        if record is None:
            raise HTTPException(status_code=404, detail="任务不存在。")
        if record.status == "running":
            raise HTTPException(status_code=409, detail="执行中的任务不能删除。")
        try:
            removed = repository.delete(task_id, raise_on_error=True)
        except (PermissionError, OSError) as error:
            raise HTTPException(
                status_code=409,
                detail="任务文件正被 AutoCAD 或其他程序占用，请关闭后重试。",
            ) from error
        if not removed:
            raise HTTPException(status_code=404, detail="任务不存在。")
    return {"task_id": task_id, "status": "deleted"}


@app.post("/api/tasks/bulk-delete")
def bulk_delete_tasks(
    request: BulkDeleteRequest,
    user: AuthenticatedUser = Depends(require_user),
) -> dict[str, Any]:
    """Delete completed local tasks and report every skipped item."""
    output_root = _web_output_root()
    repository = WebTaskRepository(output_root)
    deleted: list[str] = []
    skipped: list[dict[str, str]] = []
    for task_id in dict.fromkeys(request.task_ids):
        record = repository.get(task_id)
        if record is None:
            skipped.append({"task_id": task_id, "reason": "任务不存在。"})
            continue
        if record.status == "running":
            skipped.append({"task_id": task_id, "reason": "执行中的任务不能删除。"})
            continue
        key = (str(output_root.resolve()), task_id)
        with _task_mutation_lock(output_root, task_id, blocking=False) as acquired:
            if not acquired:
                skipped.append({"task_id": task_id, "reason": "任务正在更新标注位置，暂不能删除。"})
                continue
            with _JOBS_LOCK:
                if key in _ACTIVE_JOBS or key in _ACTIVE_LAYOUT_UPDATES:
                    skipped.append({"task_id": task_id, "reason": "执行中的任务不能删除。"})
                    continue
            record = repository.get(task_id)
            if record is None:
                skipped.append({"task_id": task_id, "reason": "任务删除时已不存在。"})
                continue
            if record.status == "running":
                skipped.append({"task_id": task_id, "reason": "执行中的任务不能删除。"})
                continue
            try:
                removed = repository.delete(task_id, raise_on_error=True)
            except (PermissionError, OSError):
                skipped.append({"task_id": task_id, "reason": "任务文件正被 AutoCAD 或其他程序占用，无法删除。"})
                continue
            if removed:
                deleted.append(task_id)
            else:
                skipped.append({"task_id": task_id, "reason": "任务删除时已不存在。"})
    return {"deleted": deleted, "skipped": skipped}


def generate_design(
    request: GenerationRequest,
    user: AuthenticatedUser | None = None,
    *,
    initialized_task: tuple[str, Path, Path] | None = None,
) -> dict[str, Any]:
    """Run the existing release-gated generator in an isolated task directory."""
    machine = _load_matching_machine(request.design)
    if machine.guide_sections == 2:
        return _generate_dual_guide_design(
            request.design,
            machine,
            user=user,
            initialized_task=initialized_task,
        )

    # Validate before starting a generator subprocess so malformed data never
    # produces an output directory that looks like a legitimate task.
    if initialized_task is None:
        _validate_design_for_generation(request.design)
    task_id, task_dir, input_path = initialized_task or _initialize_task(request.design, user)
    manage_status = initialized_task is None
    command = [sys.executable]
    if getattr(sys, "frozen", False):
        command.append("generate-machine")
    else:
        command.extend(("-m", "src.generate_machine"))
    command.extend([
        "--machine-id",
        machine.machine_id,
        "--input-json",
        str(input_path),
        "--output-dir",
        str(task_dir / "artifacts"),
    ])
    timeout_seconds = _generation_timeout_seconds()
    env = {
        **os.environ,
        "PYTHONIOENCODING": "utf-8",
        **(
            {"CAD_GENERATION_PROGRESS_FILE": str(task_dir / PROGRESS_FILENAME)}
            if initialized_task is not None
            else {}
        ),
    }
    try:
        completed = _run_generator_subprocess(
            command,
            cwd=PROJECT_ROOT,
            env=env,
            timeout_seconds=timeout_seconds,
            cancel_event=_CURRENT_CANCEL_EVENT.get(),
        )
    except _TaskCancelledError as error:
        message = str(error) or "任务已取消。"
        if manage_status:
            WebTaskRepository(task_dir.parent).finish(task_dir, status="failed", error=message)
        raise
    except subprocess.TimeoutExpired:
        message = f"生成进程超过 {timeout_seconds} 秒未响应，已安全终止。"
        if manage_status:
            WebTaskRepository(task_dir.parent).finish(task_dir, status="failed", error=message)
        return _single_guide_failure_response(
            task_id,
            task_dir,
            message,
            stdout="",
            user=user,
        )
    except OSError as error:
        message = f"生成进程启动失败：{error}"
        if manage_status:
            WebTaskRepository(task_dir.parent).finish(task_dir, status="failed", error=message)
        return _single_guide_failure_response(
            task_id,
            task_dir,
            message,
            stdout="",
            user=user,
        )
    except Exception as error:
        message = f"生成进程执行异常：{error}"
        if manage_status:
            WebTaskRepository(task_dir.parent).finish(task_dir, status="failed", error=message)
        return _single_guide_failure_response(
            task_id,
            task_dir,
            message,
            stdout="",
            user=user,
        )

    result = {
        "task_id": task_id,
        "task_directory": str(task_dir),
        "ok": completed.returncode == 0,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }
    try:
        if completed.returncode != 0:
            message = completed.stderr.strip() or "生成进程未成功完成。"
            failure_report = _read_latest_task_report(task_dir)
            if failure_report is not None and failure_report.get("release_allowed") is False:
                message = _format_validation_failure_message(failure_report, message)
            if manage_status:
                WebTaskRepository(task_dir.parent).finish(
                    task_dir,
                    status="failed",
                    error=message,
                )
            return {
                **result,
                "ok": False,
                "stderr": message,
                "release_allowed": False,
                "preview": _task_preview_payload(task_id, task_dir, failure_report or {}),
                "files": _diagnostic_failure_files(task_id, task_dir, failure_report, user=user),
                "audit_summary": (
                    _build_audit_summary(failure_report)
                    if failure_report is not None
                    else None
                ),
                "dwg_export": (
                    failure_report.get("dwg_export")
                    if failure_report is not None
                    else None
                ),
            }

        report_path = next((task_dir / "artifacts").glob("**/*_report.json"), None)
        if report_path is None:
            message = "生成未写出 report.json。"
            if manage_status:
                WebTaskRepository(task_dir.parent).finish(task_dir, status="failed", error=message)
            return {
                **result,
                "ok": False,
                "release_allowed": False,
                "stderr": message,
                "files": _diagnostic_failure_files(task_id, task_dir, None, user=user),
            }
        try:
            report = json.loads(read_text_with_retry(report_path))
        except (OSError, json.JSONDecodeError) as error:
            message = f"report.json 读取失败：{error}"
            if manage_status:
                WebTaskRepository(task_dir.parent).finish(task_dir, status="failed", error=message)
            return {
                **result,
                "ok": False,
                "release_allowed": False,
                "stderr": message,
                "files": _diagnostic_failure_files(task_id, task_dir, None, user=user),
            }
        release_allowed = bool(report.get("release_allowed"))
        if release_allowed:
            _add_autocad_2007_dwg_export(report)
            atomic_write_text(report_path, json.dumps(report, ensure_ascii=False, indent=2))
        error_message = (
            None
            if release_allowed
            else _format_validation_failure_message(
                report,
                "完整 DXF 校验未通过，release.dxf 未输出。",
            )
        )
        if manage_status:
            WebTaskRepository(task_dir.parent).finish(
                task_dir,
                status="passed" if release_allowed else "failed",
                error=error_message,
            )
            if release_allowed and get_storage_mode() == "compact":
                compact_task_artifacts(task_dir)
        files = _task_file_payload(
            task_id,
            task_dir,
            report,
            user=user,
            allow_release=release_allowed,
        )
        return {
            **result,
            "ok": release_allowed,
            "stderr": result["stderr"] if release_allowed else (error_message or ""),
            "release_allowed": release_allowed,
            "report": report,
            "audit_summary": _build_audit_summary(report),
            "dwg_export": report.get("dwg_export"),
            "preview": _task_preview_payload(task_id, task_dir, report),
            "files": files,
            "storage_compacted": _is_storage_compacted(release_allowed, files),
            "dimension_offsets": normalize_dimension_offsets(request.design.dimension_offsets),
        }
    except Exception as error:
        message = f"任务输出整理失败：{error}"
        if manage_status:
            WebTaskRepository(task_dir.parent).finish(task_dir, status="failed", error=message)
        return _single_guide_failure_response(
            task_id,
            task_dir,
            message,
            stdout=completed.stdout,
            user=user,
        )


def _single_guide_failure_response(
    task_id: str,
    task_dir: Path,
    message: str,
    *,
    stdout: str,
    user: AuthenticatedUser | None = None,
) -> dict[str, Any]:
    failure_report = _read_latest_task_report(task_dir)
    return {
        "task_id": task_id,
        "task_directory": str(task_dir),
        "ok": False,
        "release_allowed": False,
        "stdout": stdout,
        "stderr": message,
        "preview": _task_preview_payload(task_id, task_dir, failure_report or {}),
        "files": _diagnostic_failure_files(task_id, task_dir, failure_report, user=user),
        "audit_summary": (
            _build_audit_summary(failure_report)
            if failure_report is not None
            else None
        ),
        "dwg_export": (
            failure_report.get("dwg_export")
            if failure_report is not None
            else None
        ),
    }


def _generation_timeout_seconds() -> int:
    raw = os.getenv("CAD_GENERATION_TIMEOUT_SECONDS")
    if not raw:
        return GENERATION_SUBPROCESS_TIMEOUT_SECONDS
    try:
        value = int(raw)
    except ValueError:
        return GENERATION_SUBPROCESS_TIMEOUT_SECONDS
    return max(10, value)


def _subprocess_creation_flags() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if sys.platform == "win32" else 0


def _terminate_subprocess_tree(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=5,
                creationflags=_subprocess_creation_flags(),
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass
    try:
        process.kill()
    except OSError:
        pass


def _run_generator_subprocess(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout_seconds: int,
    cancel_event: Event | None = None,
) -> subprocess.CompletedProcess[str]:
    if subprocess.run is not _DEFAULT_SUBPROCESS_RUN:
        return subprocess.run(
            command,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            check=False,
            timeout=timeout_seconds,
            creationflags=_subprocess_creation_flags(),
        )
    if cancel_event is not None and cancel_event.is_set():
        raise _TaskCancelledError("任务已取消。")
    popen_kwargs: dict[str, Any] = {
        "cwd": cwd,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "env": env,
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = _subprocess_creation_flags() | int(
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
    else:
        popen_kwargs["start_new_session"] = True
    process = subprocess.Popen(command, **popen_kwargs)
    deadline = time.monotonic() + timeout_seconds
    while True:
        if cancel_event is not None and cancel_event.is_set():
            _terminate_subprocess_tree(process)
            try:
                process.communicate(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
            raise _TaskCancelledError("任务已取消。")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _terminate_subprocess_tree(process)
            try:
                stdout, stderr = process.communicate(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                stdout, stderr = "", ""
            raise subprocess.TimeoutExpired(command, timeout_seconds, output=stdout, stderr=stderr)
        slice_timeout = min(0.15, remaining) if cancel_event is not None else remaining
        try:
            stdout, stderr = process.communicate(timeout=slice_timeout)
            return subprocess.CompletedProcess(
                command,
                process.returncode,
                stdout=stdout or "",
                stderr=stderr or "",
            )
        except subprocess.TimeoutExpired:
            continue


@app.post("/api/tasks/{task_id}/dimension-layout")
def update_task_dimension_layout(
    task_id: str,
    request: DimensionLayoutUpdateRequest,
    user: AuthenticatedUser = Depends(require_user),
) -> dict[str, Any]:
    """Re-export an existing task with custom CAD-safe dimension offsets.

    Rebuilds cleanly from ``input.json`` inside an isolated temporary staging
    directory so both ``full`` and ``compact`` storage modes work identically.
    If any release gate fails (for example text overlap), existing formal
    artifacts on disk remain 100% untouched and HTTP 422 is returned.
    """
    output_root = _web_output_root()
    repository = WebTaskRepository(output_root)
    record = repository.get(task_id)
    if record is None:
        raise HTTPException(status_code=404, detail="任务不存在。")
    key = (str(record.task_dir.parent.resolve()), task_id)
    with _JOBS_LOCK:
        active = key in _ACTIVE_JOBS
    if record.status == "running" or active:
        raise HTTPException(status_code=409, detail="任务正在生成中，请等待完成后再调整标注位置。")

    with _task_mutation_lock(record.task_dir.parent, task_id, blocking=True):
        with _JOBS_LOCK:
            if key in _ACTIVE_JOBS:
                raise HTTPException(status_code=409, detail="任务正在生成中，请等待完成后再调整标注位置。")
            _ACTIVE_LAYOUT_UPDATES.add(key)
        try:
            record = repository.get(task_id)
            if record is None:
                raise HTTPException(status_code=404, detail="任务不存在。")
            if record.status == "running":
                raise HTTPException(status_code=409, detail="任务正在生成中，请等待完成后再调整标注位置。")

            normalized_offsets = normalize_dimension_offsets(request.dimension_offsets)
            design_payload = dict(record.design)
            if normalized_offsets:
                design_payload["dimension_offsets"] = normalized_offsets
            else:
                design_payload.pop("dimension_offsets", None)
            try:
                updated_design = DesignInput(**design_payload)
            except Exception as error:
                raise HTTPException(
                    status_code=422,
                    detail=f"任务输入快照无效，无法更新标注位置：{error}",
                ) from error

            machine = _load_matching_machine(updated_design)
            try:
                finished, pre_grinding, profile, input_rule = _build_profile_for_design(
                    updated_design,
                    machine,
                )
            except (TypeError, ValueError) as error:
                raise HTTPException(status_code=422, detail=str(error)) from error

            task_dir = record.task_dir.resolve()
            with TemporaryDirectory(
                prefix="cad-layout-stage-",
                ignore_cleanup_errors=True,
            ) as temp_dir:
                stage_root = Path(temp_dir)
                if machine.guide_sections == 2:
                    staged = _stage_dual_guide_layout_update(
                        stage_root=stage_root,
                        task_dir=task_dir,
                        design=updated_design,
                        machine=machine,
                        profile=profile,
                        pre_grinding=pre_grinding,
                        input_rule=input_rule,
                        normalized_offsets=normalized_offsets,
                    )
                else:
                    staged = _stage_single_guide_layout_update(
                        stage_root=stage_root,
                        task_dir=task_dir,
                        design=updated_design,
                        machine=machine,
                        finished=finished,
                        profile=profile,
                        input_rule=input_rule,
                        normalized_offsets=normalized_offsets,
                    )

                report = staged["report"]
                if not bool(report.get("release_allowed")):
                    detail = _format_validation_failure_message(
                        report,
                        "标注位置校验未通过，原正式图纸保持不变。",
                    )
                    raise HTTPException(status_code=422, detail=detail)

                staged_release_dxf: Path = staged["staged_release_dxf"]
                _check_layout_geometry(record, staged)
                audit_by_handle = _build_dimension_audit_by_handle(report, stage_root)
                scene = scene_from_dxf(
                    staged_release_dxf,
                    machine,
                    source="release_dxf",
                    audit_by_handle=audit_by_handle,
                )
                if normalized_offsets:
                    rendered_keys = {
                        item.get("dim_key")
                        for view in scene["views"]
                        for item in view["primitives"]
                    }
                    if any(offset["dim_key"] not in rendered_keys for offset in normalized_offsets):
                        raise HTTPException(
                            status_code=422,
                            detail="部分标注无法匹配当前图纸，请刷新后重试。原正式图纸已保留。",
                        )

                _add_autocad_2007_dwg_export(report)
                staged_release_dwg: Path | None = None
                raw_staged_dwg = report.get("paths", {}).get("release_dwg")
                if raw_staged_dwg:
                    candidate_dwg = Path(str(raw_staged_dwg))
                    if candidate_dwg.is_file() and candidate_dwg.stat().st_size > 0:
                        staged_release_dwg = candidate_dwg

                final_debug_dxf: Path = staged["final_debug_dxf"]
                final_release_dxf: Path = staged["final_release_dxf"]
                final_preview_png: Path = staged["final_preview_png"]
                final_report_json: Path = staged["final_report_json"]
                final_audit_json: Path = staged["final_audit_json"]
                final_release_dwg: Path | None = (
                    final_release_dxf.with_suffix(".dwg")
                    if staged_release_dwg is not None
                    else None
                )

                _rewrite_layout_report_paths(
                    report,
                    debug_dxf=final_debug_dxf,
                    release_dxf=final_release_dxf,
                    release_dwg=final_release_dwg,
                    preview_png=final_preview_png,
                )
                audit_payload = staged["dimension_audit"]
                if isinstance(audit_payload, dict):
                    audit_payload = {**audit_payload, "dxf_path": str(final_release_dxf)}

                # Promote lock-prone formal DWG FIRST and roll back cleanly if any file is locked,
                # so task_dir never splits into new DXF + old DWG.
                operations: list[tuple[str, Path, Any]] = []
                previous_dwg = resolve_task_artifact_path(
                    (record.report or {}).get("paths", {}).get("release_dwg"),
                    task_dir,
                    allow_basename=False,
                )
                dwg_target = final_release_dxf.with_suffix(".dwg")
                if previous_dwg is not None and previous_dwg != dwg_target:
                    raise HTTPException(status_code=409, detail="原 DWG 路径已变化，请另建任务生成图纸。")
                if staged_release_dwg is not None and final_release_dwg is not None:
                    if final_release_dwg.exists() and previous_dwg is None:
                        raise HTTPException(status_code=409, detail="同名 DWG 不属于当前任务，已保留原文件。")
                    operations.append(("dwg", final_release_dwg, staged_release_dwg))
                elif previous_dwg is not None:
                    operations.append(("retire_dwg", previous_dwg, None))
                operations.extend(
                    [
                        ("file", final_release_dxf, staged_release_dxf),
                        ("file", final_debug_dxf, staged["staged_debug_dxf"]),
                        ("file", final_preview_png, staged["staged_preview_png"]),
                        (
                            "text",
                            final_audit_json,
                            json.dumps(audit_payload, ensure_ascii=False, indent=2) + "\n",
                        ),
                        (
                            "text",
                            final_report_json,
                            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                        ),
                        (
                            "text",
                            task_dir / "input.json",
                            json.dumps(
                                _serialize_design_input(updated_design),
                                ensure_ascii=False,
                                indent=2,
                            ),
                        ),
                    ]
                )
                _promote_layout_artifacts_transactionally(
                    stage_root=stage_root,
                    operations=operations,
                )

                repository.finish(task_dir, status="passed")

                if get_storage_mode() == "compact":
                    compact_task_artifacts(task_dir)

                files = _task_file_payload(
                    task_id,
                    task_dir,
                    report,
                    user=user,
                    allow_release=True,
                )
                preview = _task_preview_payload(task_id, task_dir, report)
                audit_summary = _build_audit_summary(report)
                storage_compacted = _is_storage_compacted(True, files)

                existing_progress = read_progress(task_dir)
                if isinstance(existing_progress, dict):
                    prev_result = (
                        dict(existing_progress["result"])
                        if isinstance(existing_progress.get("result"), dict)
                        else {}
                    )
                    updated_result = {
                        **prev_result,
                        "task_id": task_id,
                        "ok": True,
                        "release_allowed": True,
                        "stderr": "",
                        "report": report,
                        "audit_summary": audit_summary,
                        "dwg_export": report.get("dwg_export"),
                        "preview": preview,
                        "files": files,
                        "storage_compacted": storage_compacted,
                        "dimension_offsets": normalized_offsets,
                    }
                    _persist_progress_result(task_dir, updated_result, scene=scene)

                return {
                    "ok": True,
                    "release_allowed": True,
                    "task_id": task_id,
                    "scene": scene,
                    "files": files,
                    "preview": preview,
                    "report": report,
                    "audit_summary": audit_summary,
                    "dwg_export": report.get("dwg_export"),
                    "storage_compacted": storage_compacted,
                    "dimension_offsets": normalized_offsets,
                }
        finally:
            with _JOBS_LOCK:
                _ACTIVE_LAYOUT_UPDATES.discard(key)


def _stage_single_guide_layout_update(
    *,
    stage_root: Path,
    task_dir: Path,
    design: DesignInput,
    machine: MachineConfig,
    finished: Any,
    profile: TileSection | BlockGuideSection,
    input_rule: dict[str, Any],
    normalized_offsets: list[dict[str, Any]],
) -> dict[str, Any]:
    if isinstance(profile, TileSection):
        validation = validate_tile_section(profile)
        if not validation.ok:
            raise HTTPException(
                status_code=422,
                detail="导轨几何校验失败：" + "; ".join(validation.errors),
            )
    stem = build_profile_output_stem(design.finished_spec, profile, machine.machine_name)
    stage_machine_dir = stage_root / "artifacts" / machine.machine_id
    dxf_dir = stage_machine_dir / "dxf"
    preview_dir = stage_machine_dir / "preview"
    report_dir = stage_machine_dir / "reports"
    dxf_dir.mkdir(parents=True, exist_ok=True)
    preview_dir.mkdir(parents=True, exist_ok=True)
    report_dir.mkdir(parents=True, exist_ok=True)

    staged_debug_dxf = dxf_dir / f"{stem}（调试）.dxf"
    staged_release_dxf = dxf_dir / f"{stem}.dxf"
    staged_candidate_dxf = dxf_dir / f"{stem}（正式候选）.dxf"
    staged_preview_png = preview_dir / f"{stem}.png"
    staged_report_json = report_dir / f"{stem}_report.json"
    staged_audit_json = report_dir / f"{stem}_dimension_definition_point_audit.json"

    offsets_arg = normalized_offsets or None
    debug_doc = build_dxf_document(
        profile,
        output_mode="debug",
        machine_id=machine.machine_id,
        machine_config_override=machine,
        dimension_offsets=offsets_arg,
    )
    debug_doc.saveas(staged_debug_dxf)

    release_doc = build_dxf_document(
        profile,
        output_mode="release",
        machine_id=machine.machine_id,
        machine_config_override=machine,
        dimension_offsets=offsets_arg,
    )
    release_doc.saveas(staged_candidate_dxf)

    with _PREVIEW_WRITE_LOCK:
        if isinstance(profile, TileSection):
            write_png_preview(
                profile,
                staged_preview_png,
                side_layout=machine.side_layout,
                machine_name=f"{machine.machine_id} {machine.guide_length:.0f}mm",
            )
        else:
            write_block_png_preview(profile, machine, staged_preview_png)

    dimension_audit = write_dimension_definition_point_audit(
        staged_candidate_dxf,
        profile,
        machine,
        staged_audit_json,
        doc=release_doc,
    )
    report = write_validation_report_json(
        profile,
        finished,
        machine,
        debug_dxf=staged_debug_dxf,
        release_dxf=staged_release_dxf,
        preview_png=staged_preview_png,
        report_path=staged_report_json,
        release_inspection_dxf=staged_candidate_dxf,
        input_rule=input_rule,
        dimension_definition_point_audit=dimension_audit,
        release_doc=release_doc,
    )
    if not bool(report.get("release_allowed")):
        staged_candidate_dxf.unlink(missing_ok=True)
        detail = _format_validation_failure_message(
            report,
            "完整 DXF 校验未通过，原正式图纸保持不变。",
        )
        raise HTTPException(status_code=422, detail=detail)

    replace_with_retry(staged_candidate_dxf, staged_release_dxf)
    report["paths"]["release_inspection_dxf"] = str(staged_release_dxf)
    if isinstance(report.get("inspection"), dict):
        report["inspection"]["dxf_path"] = str(staged_release_dxf)

    final_machine_dir = task_dir / "artifacts" / machine.machine_id
    return {
        "report": report,
        "dimension_audit": dimension_audit,
        "staged_debug_dxf": staged_debug_dxf,
        "staged_release_dxf": staged_release_dxf,
        "staged_preview_png": staged_preview_png,
        "final_debug_dxf": final_machine_dir / "dxf" / staged_debug_dxf.name,
        "final_release_dxf": final_machine_dir / "dxf" / staged_release_dxf.name,
        "final_preview_png": final_machine_dir / "preview" / staged_preview_png.name,
        "final_report_json": final_machine_dir / "reports" / staged_report_json.name,
        "final_audit_json": final_machine_dir / "reports" / staged_audit_json.name,
    }


def _stage_dual_guide_layout_update(
    *,
    stage_root: Path,
    task_dir: Path,
    design: DesignInput,
    machine: MachineConfig,
    profile: TileSection | BlockGuideSection,
    pre_grinding: Any,
    input_rule: dict[str, Any],
    normalized_offsets: list[dict[str, Any]],
) -> dict[str, Any]:
    artifact_stem = build_profile_output_stem(
        design.finished_spec,
        profile,
        machine.machine_name,
    )
    stage_artifacts = stage_root / "artifacts"
    staged_preview_png = stage_artifacts / f"{artifact_stem}.png"
    try:
        dual_result = DualGuideTemplateEngine(machine).write_debug_release_and_report(
            profile,
            pre_grinding,
            stage_artifacts,
            input_rule=input_rule,
            artifact_stem=artifact_stem,
            dimension_offsets=normalized_offsets or None,
        )
    except Exception as error:
        failure_report = _read_latest_task_report(stage_root)
        fallback = str(error) or "双导轨标注位置校验未通过，原正式图纸保持不变。"
        detail = (
            _format_validation_failure_message(failure_report, fallback)
            if failure_report is not None and failure_report.get("release_allowed") is False
            else fallback
        )
        raise HTTPException(status_code=422, detail=detail) from error

    with _PREVIEW_WRITE_LOCK:
        if isinstance(profile, TileSection):
            write_png_preview(
                profile,
                staged_preview_png,
                side_layout=machine.side_layout,
                machine_name=f"{machine.machine_id} {machine.guide_length:.0f}mm",
            )
        else:
            write_block_png_preview(profile, machine, staged_preview_png)

    report = dual_result["report"]
    staged_debug_dxf: Path = dual_result["debug_dxf"]
    staged_release_dxf: Path = dual_result["release_dxf"]
    staged_report_json: Path = dual_result["report_json"]
    staged_audit_json: Path = dual_result["dimension_definition_point_audit_json"]
    report["paths"] = {
        "debug_dxf": str(staged_debug_dxf),
        "release_dxf": str(staged_release_dxf),
        "preview_png": str(staged_preview_png),
    }
    try:
        dimension_audit = json.loads(read_text_with_retry(staged_audit_json))
    except (OSError, json.JSONDecodeError):
        dimension_audit = report.get("dimension_definition_point_audit") or {}

    final_artifacts = task_dir / "artifacts"
    return {
        "report": report,
        "dimension_audit": dimension_audit,
        "staged_debug_dxf": staged_debug_dxf,
        "staged_release_dxf": staged_release_dxf,
        "staged_preview_png": staged_preview_png,
        "final_debug_dxf": final_artifacts / staged_debug_dxf.name,
        "final_release_dxf": final_artifacts / staged_release_dxf.name,
        "final_preview_png": final_artifacts / staged_preview_png.name,
        "final_report_json": final_artifacts / staged_report_json.name,
        "final_audit_json": final_artifacts / staged_audit_json.name,
    }


def _rewrite_layout_report_paths(
    report: dict[str, Any],
    *,
    debug_dxf: Path,
    release_dxf: Path,
    release_dwg: Path | None,
    preview_png: Path,
) -> None:
    paths = report.setdefault("paths", {})
    paths["debug_dxf"] = str(debug_dxf)
    paths["release_dxf"] = str(release_dxf)
    paths["preview_png"] = str(preview_png)
    if "debug_dxf" in report:
        report["debug_dxf"] = str(debug_dxf)
    if "release_dxf" in report:
        report["release_dxf"] = str(release_dxf)
    if "release_inspection_dxf" in paths:
        paths["release_inspection_dxf"] = str(release_dxf)
    if release_dwg is not None:
        paths["release_dwg"] = str(release_dwg)
    else:
        paths.pop("release_dwg", None)
    if isinstance(report.get("inspection"), dict):
        report["inspection"]["dxf_path"] = str(release_dxf)
    if isinstance(report.get("dimension_definition_point_audit"), dict):
        report["dimension_definition_point_audit"]["dxf_path"] = str(release_dxf)


def _check_layout_geometry(record: StoredWebTask, staged: dict[str, Any]) -> None:
    """A layout edit cannot migrate an older task to a different machining profile."""
    import ezdxf

    original = record.report or {}
    previous = original.get("release_geometry_sha256")
    candidate = staged["report"].get("release_geometry_sha256")
    previous_path = resolve_task_artifact_path(
        original.get("paths", {}).get("release_dxf"),
        record.task_dir.resolve(),
        allow_basename=False,
    )
    if record.status != "passed" or not original.get("release_allowed"):
        raise HTTPException(status_code=409, detail="仅已通过校验的正式图纸可调整标注。")
    if previous_path is not None:
        if previous_path != staged["final_release_dxf"]:
            raise HTTPException(status_code=409, detail="原 DXF 路径已变化，请另建任务生成图纸。")
        try:
            measured = release_geometry_digest(ezdxf.readfile(previous_path))
        except (OSError, ezdxf.DXFError) as error:
            raise HTTPException(status_code=409, detail="无法复核原 DXF，请保留原图并另建任务。") from error
        if previous and previous != measured:
            raise HTTPException(status_code=409, detail="原 DXF 几何已被修改，请另建任务。")
        previous = measured
    if not previous or previous != candidate:
        raise HTTPException(
            status_code=409,
            detail="无法确认型腔和机台几何与原图一致。已保留原图，请复用参数另建任务。",
        )


@app.get("/api/tasks/{task_id}/files/{relative_path:path}")
def read_task_file(
    task_id: str,
    relative_path: str,
    user: AuthenticatedUser = Depends(require_user),
) -> FileResponse:
    """Serve only files generated inside one Web task directory."""
    requested = _resolve_task_file(task_id, relative_path)
    return FileResponse(
        requested,
        filename=requested.name,
        content_disposition_type="inline" if requested.suffix.lower() == ".png" else "attachment",
    )


@app.post("/api/tasks/{task_id}/open")
def open_task_file(
    task_id: str,
    request: OpenTaskFileRequest,
    user: AuthenticatedUser = Depends(require_user),
) -> dict[str, str]:
    """Open an authorized task artifact with the system default application."""

    requested = _resolve_task_file(task_id, request.relative_path)
    if requested.suffix.lower() not in {".dxf", ".dwg", ".png", ".json"}:
        raise HTTPException(status_code=415, detail="该文件类型不允许直接打开。")
    try:
        _launch_local_file(requested)
    except OSError as error:
        raise HTTPException(
            status_code=503,
            detail=f"无法调用本机默认程序打开文件：{error}",
        ) from error
    return {"status": "opened", "name": requested.name}


def _resolve_task_file(task_id: str, relative_path: str) -> Path:
    if not task_id.isalnum() or len(task_id) != 12:
        raise HTTPException(status_code=404, detail="任务不存在。")
    output_root = _web_output_root()
    unresolved_task_dir = output_root / task_id
    if unresolved_task_dir.is_symlink():
        raise HTTPException(status_code=404, detail="任务不存在。")
    task_dir = unresolved_task_dir.resolve()
    requested = (task_dir / relative_path).resolve()
    if not requested.is_relative_to(task_dir) or not requested.is_file():
        raise HTTPException(status_code=404, detail="生成文件不存在。")
    if "正式候选" in requested.name or "candidate" in requested.stem.lower():
        raise HTTPException(status_code=404, detail="候选图纸不可下载。")
    record = WebTaskRepository(output_root).get(task_id)
    stem_lower = requested.stem.lower()
    is_debug = (
        "调试" in requested.name
        or stem_lower in {"debug", "debug_dxf"}
        or stem_lower.endswith(("_debug", "-debug"))
    )
    if requested.suffix.lower() in {".dxf", ".dwg"} and not is_debug:
        if (
            record is None
            or record.status != "passed"
            or (record.report is not None and not bool(record.report.get("release_allowed")))
        ):
            raise HTTPException(status_code=404, detail="正式图纸尚未通过校验。")
        if record.report and "paths" in record.report:
            key = "release_dwg" if requested.suffix.lower() == ".dwg" else "release_dxf"
            paths = record.report["paths"]
            if key in paths or (key == "release_dwg" and "dwg_export" in record.report):
                if resolve_task_artifact_path(paths.get(key), task_dir, allow_basename=False) != requested:
                    raise HTTPException(status_code=404, detail="当前任务未提供该正式图纸。")
    return requested


def _launch_local_file(path: Path) -> None:
    if sys.platform == "darwin":
        command = ["open", str(path)]
    elif os.name == "nt":
        os.startfile(path)  # type: ignore[attr-defined]
        return
    else:
        command = ["xdg-open", str(path)]
    subprocess.Popen(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _load_matching_machine(design: DesignInput) -> MachineConfig:
    try:
        machine = load_machine_config(design.machine_type)
    except (FileNotFoundError, KeyError, ValueError) as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    if machine.guide_type != design.guide_rail_type:
        raise HTTPException(status_code=422, detail="导轨类型与所选机台配置不一致。")
    if list(machine.wheel_positions) != design.wheel_sequence:
        raise HTTPException(status_code=422, detail="砂轮顺序与所选机台配置不一致。")
    expected_first_side = _first_wheel_side(machine)
    if design.first_wheel_side != expected_first_side:
        raise HTTPException(
            status_code=422,
            detail=f"第一砂轮方向与机台配置不一致，应为 {expected_first_side}。",
        )
    if design.template_coordinate_system != machine.template_coordinate_system:
        raise HTTPException(status_code=422, detail="模板坐标系与所选机台配置不一致。")
    return replace(machine, wheel_radius=design.wheel_radius)


def _build_profile_for_design(
    design: DesignInput,
    machine: MachineConfig,
) -> tuple[Any, Any, TileSection | BlockGuideSection, dict[str, Any]]:
    if machine.guide_sections == 1:
        finished, pre_grinding, profile, decision = build_single_guide_profile_from_input(
            design.model_dump(), machine
        )
        return finished, pre_grinding, profile, decision.as_dict()
    if machine.guide_sections == 2:
        return _build_dual_profile_for_web_design(design, machine)
    raise ValueError(f"Web generation does not support guide_sections={machine.guide_sections}.")


def _build_dual_profile_for_web_design(
    design: DesignInput,
    machine: MachineConfig,
) -> tuple[Any, Any, TileSection | BlockGuideSection, dict[str, Any]]:
    """Translate Web's canonical input into the existing dual-guide contract."""
    if design.tolerance:
        raise ValueError("双导轨任务不接受独立 tolerance 字段；请仅在磨前规格中填写公差。")
    finished_shape = normalize_shape(design.product_shape_after)
    pre_grinding_shape = normalize_shape(design.product_shape_before)
    shape_map = {"bread_shape": "bread", "tile_shape": "tile"}
    preform_map = {"rectangular_block": "block", "same_r_tile": "same_r_tile"}
    if finished_shape not in shape_map or pre_grinding_shape not in preform_map:
        raise ValueError("双导轨仅支持馒头/瓦型成品与方块/同 R 瓦型磨前形态。")
    finished_radii = _finished_radii_for_web_design(design.finished_spec, finished_shape)
    groove = determine_groove_profile(
        product_shape_before=pre_grinding_shape,
        product_shape_after=finished_shape,
        finished_radius_count=len(finished_radii),
        machine_type=machine.machine_id,
        guide_rail_type=machine.guide_type,
        wheel_sequence=machine.wheel_positions,
        template_rules=machine_template_rules(machine),
        finished_radii=finished_radii,
        first_wheel_side=design.first_wheel_side,
    )
    if groove.groove_profile == "manual_review" or groove.guide_profile_source is None:
        raise ValueError("; ".join(groove.warnings) or "当前双导轨输入需要人工确认。")
    dual_input = {
        "finished_product_spec": design.finished_spec,
        "pre_grinding_spec": design.pre_grinding_spec,
        "finished_product_shape": shape_map[finished_shape],
        "pre_grinding_shape": preform_map[pre_grinding_shape],
        "guide_profile_source": groove.guide_profile_source,
        "relief": design.relief,
        "single_side_or_high_requirement": design.single_side_or_high_requirement,
        "high_symmetry_requirement": design.high_symmetry_requirement,
        "large_tile_clearance": design.large_tile_clearance,
        "wheel_radius": design.wheel_radius,
    }
    finished, pre_grinding, profile, dual_decision = build_dual_guide_profile_from_input(
        dual_input,
        machine,
    )
    input_rule = {
        **dual_decision.as_dict(),
        **groove.as_dict(),
        "finished_spec": design.finished_spec,
        "product_shape_before": pre_grinding_shape,
        "product_shape_after": finished_shape,
        "machine_type": machine.machine_id,
        "guide_rail_type": machine.guide_type,
        "wheel_sequence": list(machine.wheel_positions),
        "first_wheel_side": design.first_wheel_side,
        "template_coordinate_system": machine.template_coordinate_system,
        "wheel_radius": machine.wheel_radius,
        "input_rule_valid": True,
        "input_mode": "web_explicit_input",
    }
    return finished, pre_grinding, profile, input_rule


def _finished_radii_for_web_design(finished_spec: str, finished_shape: str) -> tuple[float, ...]:
    if finished_shape == "bread_shape":
        return (parse_company_bread_spec(finished_spec).R_outer_finished,)
    tile_spec = parse_company_tile_spec(finished_spec, require_chord_tolerance=False)
    return (tile_spec.R_outer_finished, tile_spec.R_inner_finished)


def _generate_dual_guide_design(
    design: DesignInput,
    machine: MachineConfig,
    user: AuthenticatedUser | None = None,
    *,
    initialized_task: tuple[str, Path, Path] | None = None,
) -> dict[str, Any]:
    """Generate dual guides through DualGuideTemplateEngine and preserve its gate."""
    try:
        _, pre_grinding, profile, input_rule = _build_profile_for_design(design, machine)
    except (TypeError, ValueError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    task_id, task_dir, _ = initialized_task or _initialize_task(design, user)
    manage_status = initialized_task is None
    artifact_stem = build_profile_output_stem(
        design.finished_spec,
        profile,
        machine.machine_name,
    )
    preview_path = task_dir / "artifacts" / f"{artifact_stem}.png"

    def write_preview() -> None:
        with _PREVIEW_WRITE_LOCK:
            if isinstance(profile, TileSection):
                write_png_preview(
                    profile,
                    preview_path,
                    side_layout=machine.side_layout,
                    machine_name=f"{machine.machine_id} {machine.guide_length:.0f}mm",
                )
            else:
                write_block_png_preview(profile, machine, preview_path)

    normalized_offsets = normalize_dimension_offsets(design.dimension_offsets)
    try:
        result = DualGuideTemplateEngine(machine).write_debug_release_and_report(
            profile,
            pre_grinding,
            task_dir / "artifacts",
            input_rule=input_rule,
            artifact_stem=artifact_stem,
            dimension_offsets=normalized_offsets or None,
            **({"preview_callback": write_preview} if initialized_task is not None else {}),
        )
    except Exception as error:
        failure_report = _read_latest_task_report(task_dir)
        fallback = str(error) or f"双导轨生成失败（{type(error).__name__}）。"
        message = (
            _format_validation_failure_message(failure_report, fallback)
            if failure_report is not None and failure_report.get("release_allowed") is False
            else fallback
        )
        if manage_status:
            WebTaskRepository(task_dir.parent).finish(task_dir, status="failed", error=message)
        return {
            "task_id": task_id,
            "task_directory": str(task_dir),
            "ok": False,
            "release_allowed": False,
            "stdout": "",
            "stderr": message,
            "preview": _task_preview_payload(task_id, task_dir, failure_report or {}),
            "files": _diagnostic_failure_files(task_id, task_dir, failure_report, user=user),
            "audit_summary": (
                _build_audit_summary(failure_report)
                if failure_report is not None
                else None
            ),
            "dwg_export": (
                failure_report.get("dwg_export")
                if failure_report is not None
                else None
            ),
        }

    try:
        if initialized_task is None:
            write_preview()
        report = result["report"]
        report["paths"] = {
            "debug_dxf": str(result["debug_dxf"]),
            "release_dxf": str(result["release_dxf"]),
            "preview_png": str(preview_path),
        }
        if bool(report.get("release_allowed")):
            _add_autocad_2007_dwg_export(report)
        report_path = result["report_json"]
        atomic_write_text(report_path, json.dumps(report, ensure_ascii=False, indent=2))
    except Exception as error:
        message = f"任务输出整理失败：{error}"
        failure_report = _read_latest_task_report(task_dir)
        if manage_status:
            WebTaskRepository(task_dir.parent).finish(task_dir, status="failed", error=message)
        return {
            "task_id": task_id,
            "task_directory": str(task_dir),
            "ok": False,
            "release_allowed": False,
            "stdout": "",
            "stderr": message,
            "preview": _task_preview_payload(task_id, task_dir, failure_report or {}),
            "files": _diagnostic_failure_files(task_id, task_dir, failure_report, user=user),
            "audit_summary": (
                _build_audit_summary(failure_report)
                if failure_report is not None
                else None
            ),
            "dwg_export": (
                failure_report.get("dwg_export")
                if failure_report is not None
                else None
            ),
        }

    release_allowed = bool(report.get("release_allowed"))
    failure_message = (
        ""
        if release_allowed
        else _format_validation_failure_message(report, "双导轨 release 校验未通过。")
    )
    if manage_status:
        WebTaskRepository(task_dir.parent).finish(
            task_dir,
            status="passed" if release_allowed else "failed",
            error=None if release_allowed else failure_message,
        )
        if release_allowed and get_storage_mode() == "compact":
            compact_task_artifacts(task_dir)
    files = (
        _task_file_payload(task_id, task_dir, report, user=user, allow_release=True)
        if release_allowed
        else _diagnostic_failure_files(task_id, task_dir, report, user=user)
    )
    return {
        "task_id": task_id,
        "task_directory": str(task_dir),
        "ok": release_allowed,
        "stdout": "",
        "stderr": failure_message,
        "release_allowed": release_allowed,
        "report": report,
        "audit_summary": _build_audit_summary(report),
        "dwg_export": report.get("dwg_export"),
        "preview": _task_preview_payload(task_id, task_dir, report),
        "files": files,
        "storage_compacted": _is_storage_compacted(release_allowed, files),
        "dimension_offsets": normalized_offsets,
    }


def _first_wheel_side(machine: MachineConfig) -> str:
    try:
        return {"上": "upper", "下": "lower", "左": "left", "右": "right"}[machine.wheel_positions[0]]
    except (IndexError, KeyError) as error:
        raise HTTPException(status_code=500, detail="机台配置的首砂轮方向无效。") from error


def _machine_payload(machine: MachineConfig) -> dict[str, Any]:
    return {
        "id": machine.machine_id,
        "name": machine.machine_name,
        "guide_type": machine.guide_type,
        "guide_length": machine.guide_length,
        "guide_sections": machine.guide_sections,
        "wheel_positions": list(machine.wheel_positions),
        "section_outer_width": machine.section_outer_width,
        "section_center_opening": machine.section_center_opening,
        "section_center_opening_ratio": SECTION_OPENING_RATIO,
        "section_center_opening_max": machine.section_center_opening,
        "section_slot_base_height": machine.section_slot_base_height,
        "wheel_radius": machine.wheel_radius,
        "template_coordinate_system": machine.template_coordinate_system,
        "supported_by_web_generation": machine.guide_sections in {1, 2},
    }


def _initialize_task(
    design: DesignInput,
    user: AuthenticatedUser | None,
    *,
    output_root: Path | None = None,
) -> tuple[str, Path, Path]:
    output_root = output_root or _web_output_root(create=True)
    output_root.mkdir(parents=True, exist_ok=True)
    retention_days = _task_retention_days()
    if retention_days > 0:
        deleted_ids = WebTaskRepository(output_root).delete_expired(
            retention_days,
            exclude_task_ids=_active_task_ids_for_root(output_root),
        )
        _prune_task_locks(output_root, deleted_ids)
    task_id = uuid4().hex[:12]
    task_dir = output_root / task_id
    task_dir.mkdir(parents=True, exist_ok=False)
    input_path = task_dir / "input.json"
    atomic_write_text(
        input_path,
        json.dumps(_serialize_design_input(design), ensure_ascii=False, indent=2),
    )
    WebTaskRepository(output_root).initialize(
        task_dir,
        task_id=task_id,
        created_by=user.username if user is not None else None,
    )
    return task_id, task_dir, input_path


def _read_latest_task_report(task_dir: Path) -> dict[str, Any] | None:
    report_path = next(task_dir.glob("**/*_report.json"), None)
    if report_path is None or report_path.is_symlink():
        return None
    try:
        payload = json.loads(read_text_with_retry(report_path))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _load_dimension_audit_entries_from_disk(
    report: dict[str, Any] | None,
    task_dir: Path | None,
) -> list[dict[str, Any]]:
    resolved_task_dir = task_dir.resolve() if task_dir is not None else None
    candidates: list[Path] = []
    if isinstance(report, dict) and resolved_task_dir is not None:
        paths_map = report.get("paths") if isinstance(report.get("paths"), dict) else {}
        for key in (
            "dimension_audit_json",
            "dimension_definition_point_audit_json",
            "dimension_audit",
        ):
            raw_path = paths_map.get(key) or report.get(key)
            resolved = _resolve_report_artifact_path(raw_path, resolved_task_dir)
            if resolved is not None and resolved not in candidates:
                candidates.append(resolved)
    if resolved_task_dir is not None and resolved_task_dir.is_dir():
        for candidate in sorted(resolved_task_dir.glob("**/*dimension_definition_point_audit.json")):
            if candidate.is_symlink():
                continue
            resolved = candidate.resolve()
            if (
                resolved.is_file()
                and resolved.is_relative_to(resolved_task_dir)
                and resolved not in candidates
            ):
                candidates.append(resolved)
    for candidate in candidates:
        try:
            payload = json.loads(read_text_with_retry(candidate))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict) and isinstance(payload.get("dimensions"), list):
            return payload["dimensions"]
    return []


def _build_dimension_audit_by_handle(
    report: dict[str, Any] | None,
    task_dir: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Build a handle -> audit entry mapping for release scene annotation."""
    dimensions: Any = None
    if isinstance(report, dict):
        dim_audit = report.get("dimension_definition_point_audit")
        if isinstance(dim_audit, dict):
            dimensions = dim_audit.get("dimensions")
    if not isinstance(dimensions, list) or not dimensions:
        dimensions = _load_dimension_audit_entries_from_disk(report, task_dir)
    if not isinstance(dimensions, list):
        return {}
    audit_by_handle: dict[str, dict[str, Any]] = {}
    for entry in dimensions:
        if not isinstance(entry, dict):
            continue
        raw_handle = entry.get("dimension_handle") or entry.get("handle")
        if raw_handle is None:
            continue
        handle = str(raw_handle).strip()
        if not handle or handle == "0":
            continue
        audit_by_handle[handle] = entry
    return audit_by_handle


def _normalized_task_audit(report: dict[str, Any]) -> dict[str, Any]:
    release_allowed = bool(report.get("release_allowed"))
    dim_audit = report.get("dimension_definition_point_audit") or {}
    dimension_points_passed = bool(dim_audit.get("release_allowed"))

    if isinstance(report.get("inspection"), dict):
        inspection_passed = bool(report["inspection"].get("release_allowed"))
    elif isinstance(report.get("checks"), dict) and report["checks"]:
        checks = report["checks"]
        dimension_keys = {
            "all_release_dimensions_bound_to_geometry",
            "all_required_dimension_roles_pass",
        }
        non_dim_values = [
            bool(value) for key, value in checks.items() if key not in dimension_keys
        ]
        inspection_passed = bool(non_dim_values) and all(non_dim_values)
    else:
        inspection_passed = False

    workflow = report.get("workflow")
    if isinstance(workflow, list) and workflow:
        normalized_workflow = list(workflow)
    elif isinstance(report.get("checks"), dict) and report["checks"]:
        if release_allowed:
            normalized_workflow = list(WORKFLOW_STEPS)
        else:
            normalized_workflow = [
                step for step in WORKFLOW_STEPS if step != "promote_release_dxf_after_validation"
            ]
    else:
        normalized_workflow = []

    return {
        "release_allowed": release_allowed,
        "inspection_passed": inspection_passed,
        "dimension_points_passed": dimension_points_passed,
        "workflow": normalized_workflow,
    }


def _build_audit_summary(report: dict[str, Any] | None) -> dict[str, Any]:
    """Return a compact, uniform audit summary for single- and dual-guide reports."""
    if not isinstance(report, dict) or not report:
        return {
            "release_allowed": False,
            "contour_closed": False,
            "layers_clean": False,
            "dimensions_bound": False,
            "dimension_total": 0,
            "dimension_failed": 0,
            "max_point_error_mm": 0.0,
            "failure_reasons": [],
        }

    upstream_builder = getattr(_validation_report, "build_audit_summary", None)
    if callable(upstream_builder):
        try:
            upstream = upstream_builder(report)
            if isinstance(upstream, dict):
                return {
                    "release_allowed": bool(upstream.get("release_allowed")),
                    "contour_closed": bool(upstream.get("contour_closed")),
                    "layers_clean": bool(upstream.get("layers_clean")),
                    "dimensions_bound": bool(upstream.get("dimensions_bound")),
                    "dimension_total": int(upstream.get("dimension_total", 0)),
                    "dimension_failed": int(upstream.get("dimension_failed", 0)),
                    "max_point_error_mm": float(upstream.get("max_point_error_mm") or 0.0),
                    "failure_reasons": list(upstream.get("failure_reasons") or []),
                }
        except Exception:
            pass

    release_allowed = bool(report.get("release_allowed"))
    dim_audit = report.get("dimension_definition_point_audit") or {}
    dimensions = dim_audit.get("dimensions") or []
    dimension_total = len(dimensions)
    if dimension_total == 0 and isinstance(dim_audit.get("dimension_count"), int):
        dimension_total = int(dim_audit["dimension_count"])
    dimension_failed = sum(
        1 for item in dimensions if isinstance(item, dict) and not item.get("bound_to_geometry", True)
    )
    point_errors = [
        float(item["point_error"])
        for item in dimensions
        if isinstance(item, dict) and isinstance(item.get("point_error"), (int, float))
    ]
    max_point_error_mm = round(max(point_errors), 6) if point_errors else 0.0
    dimensions_bound = bool(dim_audit.get("release_allowed", False))

    failure_reasons: list[str] = []
    if isinstance(report.get("inspection"), dict):
        inspection_checks = {
            str(item.get("name")): bool(item.get("ok"))
            for item in (report["inspection"].get("checks") or [])
            if isinstance(item, dict) and item.get("name")
        }
        if "section_contour_closure" in inspection_checks:
            contour_closed = inspection_checks["section_contour_closure"]
        else:
            contour_closed = bool(report["inspection"].get("release_allowed"))
        layer_keys = [
            key
            for key in ("release_layers", "formula_text_absent", "old_parametric_geometry_absent")
            if key in inspection_checks
        ]
        layers_clean = (
            all(inspection_checks[key] for key in layer_keys)
            if layer_keys
            else bool(report["inspection"].get("release_allowed"))
        )
        for name, ok in inspection_checks.items():
            if not ok:
                failure_reasons.append(_SINGLE_CHECK_LABELS.get(name, f"几何校验未通过：{name}"))
        for check in (report.get("dual_spec_validation") or {}).get("checks") or []:
            if isinstance(check, dict) and check.get("ok") is False:
                failure_reasons.append(f"双规格校验未通过：{check.get('name')}")
        if (report.get("parametric_duplicate_audit") or {}).get("release_allowed") is False:
            failure_reasons.append("正式图存在重复参数化图元")
        if (report.get("dimension_precision_audit") or {}).get("release_allowed") is False:
            failure_reasons.append("尺寸文字小数精度不符合两位小数规范")
    elif isinstance(report.get("checks"), dict):
        checks = report["checks"]
        contour_audit = report.get("section_contour_closure_audit")
        if isinstance(contour_audit, dict) and "release_allowed" in contour_audit:
            contour_closed = bool(contour_audit["release_allowed"])
        else:
            contour_closed = bool(checks.get("section_contours_are_closed", False))
        layer_keys = [
            key
            for key in (
                "SIDE_DERIVED_release_lines_are_continuous",
                "no_legacy_4p29_dimension",
                "no_unexplained_1p80_dimension",
                "release_hides_unqualified_product_thickness",
            )
            if key in checks
        ]
        layers_clean = all(bool(checks[key]) for key in layer_keys) if layer_keys else release_allowed
        for key, value in checks.items():
            if value is False and key not in {
                "all_release_dimensions_bound_to_geometry",
                "all_required_dimension_roles_pass",
            }:
                failure_reasons.append(_DUAL_CHECK_LABELS.get(key, f"双导轨校验未通过：{key}"))
    else:
        contour_closed = False
        layers_clean = False

    for dim in dimensions:
        if isinstance(dim, dict) and not dim.get("bound_to_geometry", True):
            label = dim.get("display_text") or dim.get("dimension_role") or "未知尺寸"
            failure_reasons.append(
                f"尺寸 {label} 定义点未绑定几何（偏差 {dim.get('point_error')} mm，"
                f"允许 {dim_audit.get('point_tolerance', 0.01)} mm）"
            )
    if dim_audit.get("all_required_roles_pass") is False:
        failure_reasons.append("关键尺寸角色审计未通过")

    return {
        "release_allowed": release_allowed,
        "contour_closed": contour_closed,
        "layers_clean": layers_clean,
        "dimensions_bound": dimensions_bound,
        "dimension_total": dimension_total,
        "dimension_failed": dimension_failed,
        "max_point_error_mm": max_point_error_mm,
        "failure_reasons": list(dict.fromkeys(failure_reasons)),
    }


def _format_validation_failure_message(report: dict[str, Any] | None, fallback: str) -> str:
    if not isinstance(report, dict) or not report:
        return fallback
    base_message = validation_failure_message(report)
    if "\n" in base_message:
        return base_message
    summary = _build_audit_summary(report)
    reasons = summary.get("failure_reasons") or []
    if reasons:
        return f"{base_message}\n" + "\n".join(reasons)
    return base_message or fallback


def _task_summary_payload(
    record: StoredWebTask,
    user: AuthenticatedUser,
) -> dict[str, Any]:
    design = record.design
    report = record.report or {}
    machine_data = report.get("machine", {})
    machine_id = str(
        design.get("machine_type", machine_data.get("machine_id", report.get("machine_id", "")))
    )
    machine_name = (
        machine_data.get("machine_name")
        or report.get("machine_name")
        or _machine_name(machine_id)
    )
    release_allowed = bool(report.get("release_allowed"))
    release_permitted = record.status == "passed" and release_allowed
    files = _task_file_payload(
        record.task_id,
        record.task_dir,
        report,
        user=user,
        allow_release=release_permitted,
    )
    return {
        "task_id": record.task_id,
        "task_name": str(design.get("finished_spec", record.task_id)),
        "created_at": record.created_at,
        "updated_at": record.updated_at,
        "created_by": record.created_by,
        "can_delete": record.status != "running",
        "status": record.status,
        "error": record.error,
        "machine_id": machine_id,
        "machine_name": machine_name,
        "finished_spec": str(design.get("finished_spec", "")),
        "pre_grinding_spec": str(design.get("pre_grinding_spec", "")),
        "finished_shape": str(design.get("product_shape_after", "")),
        "pre_grinding_shape": str(design.get("product_shape_before", "")),
        "release_allowed": release_allowed,
        "storage_compacted": _is_storage_compacted(release_permitted, files),
        "derived": _task_derived_payload(report),
        "preview": _task_preview_payload(record.task_id, record.task_dir, report),
        "files": files,
    }


def _task_derived_payload(report: dict[str, Any]) -> dict[str, Any]:
    process_parameters = report.get("process_parameters", {})
    shared_parameters = report.get("shared_parameters", {})
    input_rule = report.get("input_rule", {})
    return {
        "slot_width": process_parameters.get("slot_width", {}).get(
            "slot_width", shared_parameters.get("slot_width")
        ),
        "guide_thickness": process_parameters.get("guide_thickness", {}).get(
            "result", shared_parameters.get("guide_thickness")
        ),
        "groove_profile": input_rule.get("groove_profile")
        or report.get("section_profile_type"),
    }


def _machine_name(machine_id: str) -> str:
    try:
        return load_machine_config(machine_id).machine_name
    except (FileNotFoundError, KeyError, ValueError):
        return machine_id or "未知机台"


def _task_metrics(records: list[StoredWebTask]) -> dict[str, int]:
    today = datetime.now().astimezone().date()
    return {
        "total": len(records),
        "today": sum(
            1
            for record in records
            if datetime.fromisoformat(record.created_at.replace("Z", "+00:00")).astimezone().date()
            == today
        ),
        "passed": sum(record.status == "passed" for record in records),
        "failed": sum(record.status == "failed" for record in records),
        "running": sum(record.status == "running" for record in records),
    }


def _resolve_report_artifact_path(raw_path: Any, resolved_task_dir: Path) -> Path | None:
    """Resolve an artifact path within task_dir, with relative/basename fallback for migrated tasks."""
    return resolve_task_artifact_path(raw_path, resolved_task_dir)


def _build_task_file_url(task_id: str, relative_path: str) -> str:
    return f"/api/tasks/{quote(task_id, safe='')}/files/{quote(relative_path, safe='/')}"


def _file_entry(task_id: str, resolved_task_dir: Path, candidate: Path, label: str) -> dict[str, Any]:
    relative_path = candidate.relative_to(resolved_task_dir).as_posix()
    return {
        "label": label,
        "name": candidate.name,
        "url": _build_task_file_url(task_id, relative_path),
        "task_id": task_id,
        "relative_path": relative_path,
        "can_open": True,
    }


def _task_file_payload(
    task_id: str,
    task_dir: Path,
    report: dict[str, Any],
    user: AuthenticatedUser | None = None,
    *,
    allow_release: bool | None = None,
) -> dict[str, dict[str, Any]]:
    """Expose only generated artifacts contained by the selected task."""
    files: dict[str, dict[str, Any]] = {}
    resolved_task_dir = task_dir.resolve()
    release_permitted = (
        allow_release
        if allow_release is not None
        else (report.get("release_allowed") is not False)
    )
    path_keys = {
        "release_dwg": "AutoCAD 2007 DWG",
        "debug_dxf": "debug DXF",
        "release_dxf": "release DXF",
        "preview_png": "截面预览图",
    }
    paths_map = report.get("paths", {}) if isinstance(report.get("paths"), dict) else {}
    for report_key, label in path_keys.items():
        if not release_permitted and report_key in {"release_dxf", "release_dwg"}:
            continue
        raw_path = paths_map.get(report_key) or report.get(report_key)
        candidate = _resolve_report_artifact_path(raw_path, resolved_task_dir)
        if candidate is None and report_key == "release_dwg":
            dwg_export = report.get("dwg_export")
            dwg_allowed = not isinstance(dwg_export, dict) or bool(
                dwg_export.get("generated") or dwg_export.get("succeeded")
            )
            if dwg_allowed:
                candidate = find_task_release_dwg(task_dir, report)
        if candidate is not None:
            files[report_key] = _file_entry(task_id, resolved_task_dir, candidate, label)

    for candidate in task_dir.glob("**/*dimension_definition_point_audit.json"):
        if candidate.is_symlink():
            continue
        resolved = candidate.resolve()
        if resolved.is_file() and resolved.is_relative_to(resolved_task_dir):
            files["dimension_audit"] = _file_entry(
                task_id,
                resolved_task_dir,
                resolved,
                "尺寸定义点审计",
            )
    report_path = next(iter(task_dir.glob("**/*_report.json")), None)
    if report_path is not None and not report_path.is_symlink():
        resolved = report_path.resolve()
        if resolved.is_file() and resolved.is_relative_to(resolved_task_dir):
            files["report_json"] = _file_entry(
                task_id,
                resolved_task_dir,
                resolved,
                "校验报告",
            )
    return files


def _diagnostic_failure_files(
    task_id: str,
    task_dir: Path,
    failure_report: dict[str, Any] | None,
    *,
    user: AuthenticatedUser | None = None,
) -> dict[str, dict[str, Any]]:
    """Collect safe diagnostic artifacts on failure; never expose release DXF/DWG or candidates."""
    resolved_task_dir = task_dir.resolve()
    files = _task_file_payload(
        task_id,
        task_dir,
        failure_report or {},
        user=user,
        allow_release=False,
    )
    if "debug_dxf" not in files:
        for candidate in task_dir.glob("**/*.dxf"):
            if candidate.is_symlink():
                continue
            stem_lower = candidate.stem.lower()
            is_debug = (
                "调试" in candidate.name
                or stem_lower in {"debug", "debug_dxf"}
                or stem_lower.endswith(("_debug", "-debug"))
            )
            if not is_debug:
                continue
            resolved = candidate.resolve()
            if resolved.is_file() and resolved.is_relative_to(resolved_task_dir):
                files["debug_dxf"] = _file_entry(task_id, resolved_task_dir, resolved, "debug DXF")
                break
    if "preview_png" not in files:
        for candidate in task_dir.glob("**/*.png"):
            if candidate.is_symlink():
                continue
            resolved = candidate.resolve()
            if resolved.is_file() and resolved.is_relative_to(resolved_task_dir):
                files["preview_png"] = _file_entry(task_id, resolved_task_dir, resolved, "截面预览图")
                break
    files.pop("release_dxf", None)
    files.pop("release_dwg", None)
    return files


def _task_preview_payload(
    task_id: str,
    task_dir: Path,
    report: dict[str, Any],
) -> dict[str, str] | None:
    resolved_task_dir = task_dir.resolve()
    paths_map = report.get("paths", {}) if isinstance(report.get("paths"), dict) else {}
    raw_path = paths_map.get("preview_png") or report.get("preview_png")
    preview_path = _resolve_report_artifact_path(raw_path, resolved_task_dir)
    if preview_path is None:
        return None
    relative_path = preview_path.relative_to(resolved_task_dir).as_posix()
    return {
        "label": "导轨截面预览",
        "name": preview_path.name,
        "url": _build_task_file_url(task_id, relative_path),
    }


def _task_retention_days() -> int:
    raw_value = os.getenv("CAD_TASK_RETENTION_DAYS", "0" if is_desktop_mode() else "30")
    try:
        retention_days = int(raw_value)
    except ValueError as error:
        raise HTTPException(status_code=503, detail="CAD_TASK_RETENTION_DAYS 必须是整数。") from error
    if not 0 <= retention_days <= 3650:
        raise HTTPException(
            status_code=503,
            detail="CAD_TASK_RETENTION_DAYS 必须在 0 到 3650 之间；0 表示长期保留。",
        )
    return retention_days


def _add_autocad_2007_dwg_export(report: dict[str, Any]) -> None:
    """Add a verified AC1021 DWG without changing the DXF release gate."""
    report.setdefault("paths", {}).pop("release_dwg", None)
    export: dict[str, Any] = {
        "format": AUTOCAD_2007_FORMAT_LABEL,
        "dwg_version": AUTOCAD_2007_DWG_VERSION,
        "generated": False,
        "converter_available": False,
        "error": None,
    }
    report["dwg_export"] = export
    try:
        _populate_autocad_2007_dwg_export(report, export)
    except Exception as error:  # DWG 是可选项，任何异常都不得推翻 DXF 的校验结论
        report.setdefault("paths", {}).pop("release_dwg", None)
        export["generated"] = False
        export["error"] = f"DXF 已通过校验，但 DWG 转换遇到异常：{error}"


def _populate_autocad_2007_dwg_export(report: dict[str, Any], export: dict[str, Any]) -> None:
    core_console: Path | None = None
    if dwg_conversion_available is _DEFAULT_DWG_CONVERSION_AVAILABLE:
        core_console = find_autocad_core_console()
        export["converter_available"] = core_console is not None
    else:
        export["converter_available"] = bool(dwg_conversion_available())
    if not export["converter_available"]:
        export["error"] = "未安装或未配置 AutoCAD Core Console；保留通过校验的 release DXF。"
        return
    raw_release_path = report.get("paths", {}).get("release_dxf")
    if not raw_release_path:
        export["error"] = "report.json 未包含 release_dxf 路径。"
        return
    emit("dwg_export")
    try:
        kwargs: dict[str, Any] = {"release_allowed": bool(report.get("release_allowed"))}
        if core_console is not None:
            kwargs["executable"] = core_console
        conversion = convert_release_dxf_to_autocad_2007_dwg_with_audit(
            Path(str(raw_release_path)),
            **kwargs,
        )
    except DwgConversionError as error:
        export["error"] = str(error)
        return
    report.setdefault("paths", {})["release_dwg"] = str(conversion.path)
    export["source_modelspace_entity_count"] = conversion.source_modelspace_entity_count
    export["dwg_modelspace_entity_count"] = conversion.dwg_modelspace_entity_count
    export["modelspace_entity_count_matches"] = (
        conversion.source_modelspace_entity_count
        == conversion.dwg_modelspace_entity_count
    )
    export["release_dxf_version"] = conversion.release_dxf_version
    export["conversion_dxf_version"] = conversion.conversion_dxf_version
    export["release_modelspace_entity_count"] = (
        conversion.release_modelspace_entity_count
    )
    export["legacy_dxf_compatibility_mode"] = conversion.compatibility_mode
    export["expanded_proxy_graphic_entity_count"] = (
        conversion.expanded_proxy_graphic_entity_count
    )
    export["autocad_version"] = conversion.autocad_version
    export["core_console_path"] = conversion.core_console_path
    export["generated"] = True
