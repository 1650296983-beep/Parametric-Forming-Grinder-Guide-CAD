from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

from pydantic import ValidationError
import pytest

from desktop import runtime_paths
import src.web_api as api
from src.auth import LOCAL_ADMIN
from src.dwg_converter import DwgConversionResult
from src.generation_progress import emit, progress_context, read_progress
from src.web_task_repository import (
    LEGACY_MIN_DWG_BYTES,
    WebTaskRepository,
    compact_existing_tasks,
    compact_task_artifacts,
    compute_storage_stats,
)


def _call_asgi(
    method: str,
    path: str,
    *,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    response_messages: list[dict] = []
    request_consumed = False
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(key.lower().encode(), value.encode()) for key, value in (headers or {}).items()],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    async def receive() -> dict:
        nonlocal request_consumed
        if not request_consumed:
            request_consumed = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        response_messages.append(message)

    asyncio.run(api.app(scope, receive, send))
    start = next(message for message in response_messages if message["type"] == "http.response.start")
    response_body = b"".join(
        message.get("body", b"")
        for message in response_messages
        if message["type"] == "http.response.body"
    )
    response_headers = {key.decode().lower(): value.decode() for key, value in start["headers"]}
    return start["status"], response_headers, response_body


def _sample_design_payload() -> dict[str, object]:
    return {
        "machine_type": "triple_single_down_up",
        "guide_rail_type": "single_guide",
        "wheel_sequence": ["下", "上"],
        "first_wheel_side": "lower",
        "template_coordinate_system": "section_xy_y_up",
        "finished_spec": "R9.6*8.6*42.6*2.1",
        "pre_grinding_spec": "42.6*8.6(-0.07/-0.09)*2.1(+0.01/-0.01)",
        "product_shape_after": "bread_shape",
        "product_shape_before": "rectangular_block",
        "relief": "4-1",
        "single_side_or_high_requirement": False,
        "high_symmetry_requirement": False,
        "large_tile_clearance": False,
        "wheel_radius": 80.0,
    }


def _create_task_fixture(
    root: Path,
    task_id: str,
    *,
    status: str | None = "passed",
    release_allowed: bool = True,
    stem: str = "guide",
    debug_name: str | None = None,
    debug_size: int = 2000,
    release_dxf_size: int | None = 5000,
    dwg_size: int | None = None,
    dwg_name: str | None = None,
    dwg_export: dict[str, object] | None = None,
    include_dwg_in_report: bool = True,
    write_status_file: bool = True,
) -> dict[str, Path]:
    task_dir = root / task_id
    dxf_dir = task_dir / "artifacts" / "dxf"
    preview_dir = task_dir / "artifacts" / "preview"
    report_dir = task_dir / "artifacts" / "reports"
    dxf_dir.mkdir(parents=True, exist_ok=True)
    preview_dir.mkdir(parents=True, exist_ok=True)
    report_dir.mkdir(parents=True, exist_ok=True)

    created: dict[str, Path] = {"task_dir": task_dir}
    input_path = task_dir / "input.json"
    input_path.write_text(
        json.dumps(_sample_design_payload(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    created["input_json"] = input_path

    if write_status_file and status is not None:
        status_path = task_dir / "task_status.json"
        status_path.write_text(
            json.dumps(
                {
                    "task_id": task_id,
                    "status": status,
                    "created_at": "2026-04-01T08:00:00+00:00",
                    "updated_at": "2026-04-01T08:01:00+00:00",
                    "created_by": "local-admin",
                    "error": "校验未通过" if status == "failed" else None,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        created["status_json"] = status_path

    paths_map: dict[str, str] = {}
    if debug_size > 0:
        debug_path = dxf_dir / (debug_name or f"{stem}（调试）.dxf")
        debug_path.write_bytes(b"D" * debug_size)
        paths_map["debug_dxf"] = str(debug_path)
        created["debug_dxf"] = debug_path

    if release_dxf_size is not None:
        release_dxf = dxf_dir / f"{stem}.dxf"
        release_dxf.write_bytes(b"R" * release_dxf_size)
        paths_map["release_dxf"] = str(release_dxf)
        created["release_dxf"] = release_dxf

    if dwg_size is not None:
        dwg_path = dxf_dir / (dwg_name or f"{stem}.dwg")
        dwg_path.write_bytes(b"AC1021" + b"\x00" * max(0, dwg_size - 6))
        if include_dwg_in_report:
            paths_map["release_dwg"] = str(dwg_path)
        created["release_dwg"] = dwg_path

    preview_path = preview_dir / f"{stem}.png"
    preview_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"P" * 120)
    paths_map["preview_png"] = str(preview_path)
    created["preview_png"] = preview_path

    audit_path = report_dir / f"{stem}_dimension_definition_point_audit.json"
    audit_path.write_text(
        json.dumps({"release_allowed": release_allowed, "dimensions": []}),
        encoding="utf-8",
    )
    created["audit_json"] = audit_path

    report_payload: dict[str, object] = {
        "machine_id": "triple_single_down_up",
        "machine_name": "三头机单导轨（下上）",
        "release_allowed": release_allowed,
        "paths": paths_map,
        "inspection": {"release_allowed": release_allowed, "checks": []},
        "dimension_definition_point_audit": {
            "release_allowed": release_allowed,
            "dimensions": [],
        },
    }
    if dwg_export is not None:
        report_payload["dwg_export"] = dwg_export
    report_path = report_dir / f"{stem}_report.json"
    report_path.write_text(
        json.dumps(report_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    created["report_json"] = report_path
    return created


def test_storage_mode_defaults_and_settings_override(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CAD_APP_DATA_ROOT", str(tmp_path))
    monkeypatch.delenv("CAD_DESKTOP_MODE", raising=False)
    monkeypatch.delenv("CAD_STORAGE_MODE", raising=False)
    assert runtime_paths.get_storage_mode() == "full"

    monkeypatch.setenv("CAD_STORAGE_MODE", "compact")
    assert runtime_paths.get_storage_mode() == "compact"

    monkeypatch.delenv("CAD_STORAGE_MODE", raising=False)
    monkeypatch.setenv("CAD_DESKTOP_MODE", "1")
    assert runtime_paths.get_storage_mode() == "compact"

    monkeypatch.setenv("CAD_STORAGE_MODE", "full")
    assert runtime_paths.get_storage_mode() == "full"

    runtime_paths.write_settings({"storage_mode": "compact"})
    assert runtime_paths.get_storage_mode() == "compact"

    runtime_paths.write_settings({"storage_mode": "full"})
    monkeypatch.delenv("CAD_STORAGE_MODE", raising=False)
    assert runtime_paths.get_storage_mode() == "full"


def test_compact_task_artifacts_guardrails_for_dwg_no_dwg_failed_running_and_locked(
    tmp_path: Path,
    monkeypatch,
) -> None:
    # 1. Passed task with verified DWG -> deletes debug + release DXF, keeps DWG/PNG/JSON/progress.
    with_dwg = _create_task_fixture(
        tmp_path,
        "passdwg00001",
        status="passed",
        release_allowed=True,
        dwg_size=8192,
        dwg_export={"generated": True, "converter_available": True, "error": None},
    )
    progress_file = with_dwg["task_dir"] / "generation_progress.json"
    progress_file.write_text(json.dumps({"status": "passed", "stage": "complete"}), encoding="utf-8")

    res_dwg = compact_task_artifacts(with_dwg["task_dir"])
    assert res_dwg.eligible is True
    assert res_dwg.compacted is True
    assert res_dwg.storage_compacted is True
    assert res_dwg.files_removed == 2
    assert res_dwg.bytes_freed == 7000
    assert not with_dwg["debug_dxf"].exists()
    assert not with_dwg["release_dxf"].exists()
    assert with_dwg["release_dwg"].is_file()
    assert with_dwg["preview_png"].is_file()
    assert with_dwg["report_json"].is_file()
    assert with_dwg["audit_json"].is_file()
    assert with_dwg["input_json"].is_file()
    assert with_dwg["status_json"].is_file()
    assert progress_file.is_file()

    # 2. Passed task WITHOUT DWG -> deletes debug DXF ONLY, keeps release.dxf!
    no_dwg = _create_task_fixture(
        tmp_path,
        "passnodwg002",
        status="passed",
        release_allowed=True,
        debug_name="guide_debug.dxf",
        dwg_size=None,
        dwg_export={"generated": False, "converter_available": False, "error": "未安装 AutoCAD"},
    )
    res_no_dwg = compact_task_artifacts(no_dwg["task_dir"])
    assert res_no_dwg.eligible is True
    assert res_no_dwg.compacted is True
    assert res_no_dwg.storage_compacted is False
    assert res_no_dwg.files_removed == 1
    assert not no_dwg["debug_dxf"].exists()
    assert no_dwg["release_dxf"].is_file()

    # 2b. Passed task where DWG failed even if an unverified .dwg file sits on disk -> keeps release.dxf!
    failed_dwg = _create_task_fixture(
        tmp_path,
        "faildwg00003",
        status="passed",
        release_allowed=True,
        dwg_size=8192,
        include_dwg_in_report=False,
        dwg_export={"generated": False, "converter_available": True, "error": "转换失败"},
    )
    res_failed_dwg = compact_task_artifacts(failed_dwg["task_dir"])
    assert res_failed_dwg.files_removed == 1
    assert not failed_dwg["debug_dxf"].exists()
    assert failed_dwg["release_dxf"].is_file()

    # 3. Failed task -> keeps debug.dxf untouched!
    failed_task = _create_task_fixture(
        tmp_path,
        "failed000004",
        status="failed",
        release_allowed=False,
        release_dxf_size=None,
    )
    res_failed = compact_task_artifacts(failed_task["task_dir"])
    assert res_failed.eligible is False
    assert res_failed.files_removed == 0
    assert failed_task["debug_dxf"].is_file()

    # 4. Running task -> completely untouched!
    running_task = _create_task_fixture(
        tmp_path,
        "running00005",
        status="running",
        release_allowed=True,
        dwg_size=8192,
        dwg_export={"generated": True},
    )
    res_running = compact_task_artifacts(running_task["task_dir"])
    assert res_running.eligible is False
    assert res_running.files_removed == 0
    assert running_task["debug_dxf"].is_file()
    assert running_task["release_dxf"].is_file()

    # 5. Interrupted status -> untouched!
    interrupted_task = _create_task_fixture(
        tmp_path,
        "interrup0006",
        status="interrupted",
        release_allowed=False,
        release_dxf_size=None,
    )
    res_interrupted = compact_task_artifacts(interrupted_task["task_dir"])
    assert res_interrupted.eligible is False
    assert interrupted_task["debug_dxf"].is_file()

    # 6. Windows PermissionError on locked DXF -> skips gracefully without crashing!
    locked_task = _create_task_fixture(
        tmp_path,
        "locked000007",
        status="passed",
        release_allowed=True,
        dwg_size=8192,
        dwg_export={"succeeded": True},
    )
    real_unlink = Path.unlink

    def flaky_unlink(self: Path, *args, **kwargs):
        if self == locked_task["release_dxf"]:
            raise PermissionError("locked by AutoCAD")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)
    res_locked = compact_task_artifacts(locked_task["task_dir"])
    assert res_locked.eligible is True
    assert res_locked.files_removed == 1
    assert len(res_locked.skipped_files) == 1
    assert not locked_task["debug_dxf"].exists()
    assert locked_task["release_dxf"].is_file()
    assert res_locked.storage_compacted is False


def test_new_job_compaction_with_and_without_dwg_in_compact_mode(
    tmp_path: Path,
    monkeypatch,
) -> None:
    worker = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setenv("CAD_DESKTOP_MODE", "1")
    monkeypatch.setenv("CAD_APP_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr(api, "_GENERATION_WORKER", worker)
    monkeypatch.setattr(api, "_JOB_SLOTS", {})
    monkeypatch.setattr(api, "_JOB_CAPACITY", 9)
    monkeypatch.setattr(api, "validate_design", lambda value: {})
    monkeypatch.setattr(
        api,
        "scene_from_dxf",
        lambda path, _machine, *, source, audit_by_handle=None: {
            "source": source,
            "units": "mm",
            "coordinate_system": "svg_y_down",
            "views": [],
            "saw_release_file": path.is_file(),
        },
    )

    try:
        # Case A: New passed task WITH DWG -> debug & release DXF compacted after scene extraction!
        def fake_generate_with_dwg(request, user, *, initialized_task):
            task_id, task_dir, _ = initialized_task
            dxf_dir = task_dir / "artifacts" / "dxf"
            dxf_dir.mkdir(parents=True, exist_ok=True)
            debug_dxf = dxf_dir / "guide（调试）.dxf"
            release_dxf = dxf_dir / "guide.dxf"
            release_dwg = dxf_dir / "guide.dwg"
            preview_png = task_dir / "artifacts" / "guide.png"
            report_json = task_dir / "artifacts" / "guide_report.json"
            audit_json = task_dir / "artifacts" / "guide_dimension_definition_point_audit.json"
            debug_dxf.write_bytes(b"D" * 3000)
            release_dxf.write_bytes(b"R" * 4000)
            release_dwg.write_bytes(b"AC1021" + b"\x00" * 5000)
            preview_png.write_bytes(b"\x89PNG\r\n\x1a\n")
            audit_json.write_text(json.dumps({"release_allowed": True, "dimensions": []}), encoding="utf-8")
            report = {
                "release_allowed": True,
                "paths": {
                    "debug_dxf": str(debug_dxf),
                    "release_dxf": str(release_dxf),
                    "release_dwg": str(release_dwg),
                    "preview_png": str(preview_png),
                },
                "dwg_export": {"generated": True, "converter_available": True, "error": None},
                "inspection": {"release_allowed": True, "checks": []},
                "dimension_definition_point_audit": {"release_allowed": True, "dimensions": []},
            }
            report_json.write_text(json.dumps(report), encoding="utf-8")
            return {
                "task_id": task_id,
                "ok": True,
                "release_allowed": True,
                "report": report,
                "files": api._task_file_payload(task_id, task_dir, report, user=user, allow_release=True),
            }

        monkeypatch.setattr(api, "generate_design", fake_generate_with_dwg)
        job_a = api.create_generation_job(
            api.GenerationRequest(design=api.DesignInput(**_sample_design_payload())),
            LOCAL_ADMIN,
        )
        worker.submit(lambda: None).result(timeout=10)
        task_a_id = job_a["task_id"]
        task_a_dir = runtime_paths.get_runtime_paths(create=False, migrate=False).tasks / task_a_id

        assert not (task_a_dir / "artifacts" / "dxf" / "guide（调试）.dxf").exists()
        assert not (task_a_dir / "artifacts" / "dxf" / "guide.dxf").exists()
        assert (task_a_dir / "artifacts" / "dxf" / "guide.dwg").is_file()
        assert (task_a_dir / "artifacts" / "guide.png").is_file()
        assert (task_a_dir / "artifacts" / "guide_report.json").is_file()
        assert (task_a_dir / "artifacts" / "guide_dimension_definition_point_audit.json").is_file()

        progress_a = api.get_generation_progress(task_a_id, LOCAL_ADMIN)
        assert progress_a["scene"]["saw_release_file"] is True
        assert progress_a["result"]["storage_compacted"] is True
        assert "release_dwg" in progress_a["result"]["files"]
        assert "release_dxf" not in progress_a["result"]["files"]
        assert "debug_dxf" not in progress_a["result"]["files"]

        detail_a = api.get_task(task_a_id, LOCAL_ADMIN)
        assert detail_a["storage_compacted"] is True
        assert "release_dwg" in detail_a["files"]
        assert "release_dxf" not in detail_a["files"]
        assert "debug_dxf" not in detail_a["files"]
        for entry in detail_a["files"].values():
            assert api._resolve_task_file(task_a_id, entry["relative_path"]).is_file()

        # Case B: New passed task WITHOUT DWG -> deletes debug DXF ONLY, keeps release.dxf!
        def fake_generate_without_dwg(request, user, *, initialized_task):
            task_id, task_dir, _ = initialized_task
            dxf_dir = task_dir / "artifacts" / "dxf"
            dxf_dir.mkdir(parents=True, exist_ok=True)
            debug_dxf = dxf_dir / "guide（调试）.dxf"
            release_dxf = dxf_dir / "guide.dxf"
            report_json = task_dir / "artifacts" / "guide_report.json"
            debug_dxf.write_bytes(b"D" * 3000)
            release_dxf.write_bytes(b"R" * 4000)
            report = {
                "release_allowed": True,
                "paths": {
                    "debug_dxf": str(debug_dxf),
                    "release_dxf": str(release_dxf),
                },
                "dwg_export": {"generated": False, "converter_available": False, "error": "未安装"},
                "inspection": {"release_allowed": True, "checks": []},
                "dimension_definition_point_audit": {"release_allowed": True, "dimensions": []},
            }
            report_json.write_text(json.dumps(report), encoding="utf-8")
            return {
                "task_id": task_id,
                "ok": True,
                "release_allowed": True,
                "report": report,
                "files": api._task_file_payload(task_id, task_dir, report, user=user, allow_release=True),
            }

        monkeypatch.setattr(api, "generate_design", fake_generate_without_dwg)
        job_b = api.create_generation_job(
            api.GenerationRequest(design=api.DesignInput(**_sample_design_payload())),
            LOCAL_ADMIN,
        )
        worker.submit(lambda: None).result(timeout=10)
        task_b_id = job_b["task_id"]
        task_b_dir = runtime_paths.get_runtime_paths(create=False, migrate=False).tasks / task_b_id

        assert not (task_b_dir / "artifacts" / "dxf" / "guide（调试）.dxf").exists()
        assert (task_b_dir / "artifacts" / "dxf" / "guide.dxf").is_file()

        detail_b = api.get_task(task_b_id, LOCAL_ADMIN)
        assert detail_b["storage_compacted"] is False
        assert "release_dxf" in detail_b["files"]
        assert "debug_dxf" not in detail_b["files"]
        assert "release_dwg" not in detail_b["files"]
    finally:
        worker.shutdown(wait=True)


def test_startup_lifespan_auto_compacts_legacy_and_modern_tasks_idempotently(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("CAD_RESOURCE_ROOT", str(tmp_path / "resources"))
    monkeypatch.setenv("CAD_DESKTOP_MODE", "1")
    monkeypatch.setenv("CAD_APP_DATA_ROOT", str(tmp_path))
    monkeypatch.delenv("CAD_STORAGE_MODE", raising=False)
    tasks_root = runtime_paths.get_runtime_paths(migrate=False).tasks

    # Legacy passed task WITH matching-stem .dwg >= 4096 bytes (no dwg_export, no task_status.json).
    legacy_with_dwg = _create_task_fixture(
        tasks_root,
        "legacy000001",
        status=None,
        write_status_file=False,
        release_allowed=True,
        dwg_size=LEGACY_MIN_DWG_BYTES + 512,
        include_dwg_in_report=False,
        dwg_export=None,
    )
    # Legacy passed task with undersized .dwg (< 4096 bytes) -> must keep release.dxf!
    legacy_tiny_dwg = _create_task_fixture(
        tasks_root,
        "legacy000002",
        status=None,
        write_status_file=False,
        release_allowed=True,
        dwg_size=256,
        include_dwg_in_report=False,
        dwg_export=None,
    )
    # Legacy passed task without any .dwg -> must keep release.dxf!
    legacy_no_dwg = _create_task_fixture(
        tasks_root,
        "legacy000003",
        status="passed",
        release_allowed=True,
        dwg_size=None,
        dwg_export=None,
    )
    # Failed task -> must keep debug.dxf untouched!
    failed_task = _create_task_fixture(
        tasks_root,
        "failed000004",
        status="failed",
        release_allowed=False,
        release_dxf_size=None,
    )
    # Orphan running task -> recover_interrupted_jobs marks it failed before compaction, preserving debug.dxf!
    orphan_running = _create_task_fixture(
        tasks_root,
        "orphan000005",
        status="running",
        release_allowed=False,
        release_dxf_size=None,
    )
    with progress_context(orphan_running["task_dir"]):
        emit("validation")

    before_stats = compute_storage_stats(tasks_root, storage_mode="compact")
    assert before_stats.task_count == 5
    assert before_stats.reclaimable_bytes == 2000 + 5000 + 2000 + 2000
    assert before_stats.reclaimable_file_count == 4

    async def boot_once() -> None:
        async with api._application_lifespan(api.app):
            pass

    # First launch after desktop client upgrade automatically compacts all eligible tasks!
    asyncio.run(boot_once())

    assert not legacy_with_dwg["debug_dxf"].exists()
    assert not legacy_with_dwg["release_dxf"].exists()
    assert legacy_with_dwg["release_dwg"].is_file()

    assert not legacy_tiny_dwg["debug_dxf"].exists()
    assert legacy_tiny_dwg["release_dxf"].is_file()

    assert not legacy_no_dwg["debug_dxf"].exists()
    assert legacy_no_dwg["release_dxf"].is_file()

    assert failed_task["debug_dxf"].is_file()
    assert orphan_running["debug_dxf"].is_file()
    assert WebTaskRepository(tasks_root).get("orphan000005").status == "failed"

    # Legacy compacted task still exposes release_dwg cleanly through the task detail API!
    legacy_detail = api.get_task("legacy000001", LOCAL_ADMIN)
    assert legacy_detail["storage_compacted"] is True
    assert "release_dwg" in legacy_detail["files"]
    assert "release_dxf" not in legacy_detail["files"]
    assert "debug_dxf" not in legacy_detail["files"]

    after_stats = compute_storage_stats(tasks_root, storage_mode="compact")
    assert after_stats.reclaimable_bytes == 0
    assert after_stats.reclaimable_file_count == 0
    assert after_stats.dxf_bytes == before_stats.dxf_bytes - before_stats.reclaimable_bytes
    assert after_stats.dwg_bytes == before_stats.dwg_bytes

    # Second launch is idempotent.
    asyncio.run(boot_once())
    second_stats = compute_storage_stats(tasks_root, storage_mode="compact")
    assert second_stats == after_stats


def test_startup_lifespan_does_not_compact_when_storage_mode_is_full(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("CAD_DESKTOP_MODE", "1")
    monkeypatch.setenv("CAD_APP_DATA_ROOT", str(tmp_path))
    runtime_paths.write_settings({"storage_mode": "full"})
    tasks_root = runtime_paths.get_runtime_paths(migrate=False).tasks

    task = _create_task_fixture(
        tasks_root,
        "fullmode0001",
        status="passed",
        release_allowed=True,
        dwg_size=8192,
        dwg_export={"generated": True},
    )

    async def boot_once() -> None:
        async with api._application_lifespan(api.app):
            pass

    asyncio.run(boot_once())
    assert task["debug_dxf"].is_file()
    assert task["release_dxf"].is_file()
    assert task["release_dwg"].is_file()


def test_settings_storage_stats_put_and_manual_cleanup_endpoints(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("CAD_RESOURCE_ROOT", str(tmp_path / "resources"))
    monkeypatch.setenv("CAD_DESKTOP_MODE", "1")
    monkeypatch.setenv("CAD_APP_DATA_ROOT", str(tmp_path))
    monkeypatch.delenv("CAD_STORAGE_MODE", raising=False)
    runtime_paths.write_settings({"storage_mode": "full"})
    tasks_root = runtime_paths.get_runtime_paths(migrate=False).tasks

    fake_console = tmp_path / ("AcCoreConsole.exe" if api.sys.platform == "win32" else "AcCoreConsole")
    fake_console.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_console.chmod(0o755)

    task_dwg = _create_task_fixture(
        tasks_root,
        "manual000001",
        status="passed",
        release_allowed=True,
        debug_size=1500,
        release_dxf_size=6500,
        dwg_size=8192,
        dwg_export={"generated": True},
    )
    task_no_dwg = _create_task_fixture(
        tasks_root,
        "manual000002",
        status="passed",
        release_allowed=True,
        debug_size=1200,
        release_dxf_size=4800,
        dwg_size=None,
        dwg_export={"generated": False, "converter_available": False, "error": "未安装"},
    )
    task_failed = _create_task_fixture(
        tasks_root,
        "manual000003",
        status="failed",
        release_allowed=False,
        debug_size=900,
        release_dxf_size=None,
    )

    # Save AutoCAD path, then toggle storage_mode: partial updates must not clobber each other!
    after_autocad = api.update_desktop_settings(
        api.DesktopSettingsUpdate(autocad_core_console=str(fake_console))
    )
    assert after_autocad["autocad_core_console"] == str(fake_console)
    assert after_autocad["storage_mode"] == "full"

    after_mode = api.update_desktop_settings(api.DesktopSettingsUpdate(storage_mode="compact"))
    assert after_mode["storage_mode"] == "compact"
    assert after_mode["autocad_core_console"] == str(fake_console)

    # Invalid storage_mode rejected by schema.
    with pytest.raises(ValidationError):
        api.DesktopSettingsUpdate(storage_mode="invalid")  # type: ignore[arg-type]

    # Switch back to full mode to verify manual cleanup works in ANY mode!
    api.update_desktop_settings(api.DesktopSettingsUpdate(storage_mode="full"))

    settings_payload = api.get_desktop_settings()
    storage_payload = api.get_storage_settings()
    assert settings_payload["storage_mode"] == "full"
    assert settings_payload["storage_stats"] == storage_payload
    assert storage_payload["task_count"] == 3
    assert (
        storage_payload["total_bytes"]
        == storage_payload["dxf_bytes"] + storage_payload["dwg_bytes"] + storage_payload["other_bytes"]
    )
    assert storage_payload["dxf_bytes"] == 1500 + 6500 + 1200 + 4800 + 900
    assert storage_payload["dwg_bytes"] == 8192
    assert storage_payload["reclaimable_bytes"] == 1500 + 6500 + 1200
    assert storage_payload["reclaimable_file_count"] == 3

    # Exercise HTTP routes via ASGI as well.
    status_get, _, body_get = _call_asgi("GET", "/api/settings")
    assert status_get == 200
    assert json.loads(body_get)["storage_stats"]["reclaimable_bytes"] == 9200

    status_storage, _, body_storage = _call_asgi("GET", "/api/settings/storage")
    assert status_storage == 200
    assert json.loads(body_storage)["reclaimable_file_count"] == 3

    status_invalid, _, _ = _call_asgi(
        "PUT",
        "/api/settings",
        body=json.dumps({"storage_mode": "invalid"}).encode("utf-8"),
        headers={"Content-Type": "application/json", "Origin": "http://127.0.0.1:5173"},
    )
    assert status_invalid == 422

    status_cleanup, _, body_cleanup = _call_asgi(
        "POST",
        "/api/settings/cleanup-storage",
        headers={"Origin": "http://127.0.0.1:5173"},
    )
    assert status_cleanup == 200
    cleaned = json.loads(body_cleanup)
    assert cleaned["tasks_scanned"] == 3
    assert cleaned["tasks_compacted"] == 2
    assert cleaned["files_removed"] == 3
    assert cleaned["bytes_freed"] == 9200
    assert cleaned["storage_stats"]["reclaimable_bytes"] == 0
    assert cleaned["storage_stats"]["reclaimable_file_count"] == 0
    assert cleaned["storage_stats"]["dwg_bytes"] == 8192
    assert cleaned["storage_stats"]["dxf_bytes"] == 4800 + 900

    assert not task_dwg["debug_dxf"].exists()
    assert not task_dwg["release_dxf"].exists()
    assert task_dwg["release_dwg"].is_file()
    assert not task_no_dwg["debug_dxf"].exists()
    assert task_no_dwg["release_dxf"].is_file()
    assert task_failed["debug_dxf"].is_file()


def test_sync_dual_guide_generate_compacts_when_compact_mode_enabled(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("CAD_DESKTOP_MODE", "1")
    monkeypatch.setenv("CAD_APP_DATA_ROOT", str(tmp_path))
    monkeypatch.delenv("CAD_STORAGE_MODE", raising=False)

    def fake_convert(source_dxf: Path, **_kwargs) -> DwgConversionResult:
        dwg_path = source_dxf.with_suffix(".dwg")
        dwg_path.write_bytes(b"AC1021" + b"\x00" * 6000)
        return DwgConversionResult(
            path=dwg_path,
            source_modelspace_entity_count=100,
            dwg_modelspace_entity_count=100,
            release_dxf_version="AC1032",
            conversion_dxf_version="AC1027",
            release_modelspace_entity_count=100,
            autocad_version="2024",
            core_console_path="/fake/AcCoreConsole",
        )

    monkeypatch.setattr(api, "dwg_conversion_available", lambda: True)
    monkeypatch.setattr(
        api,
        "convert_release_dxf_to_autocad_2007_dwg_with_audit",
        fake_convert,
    )

    dual_design = api.DesignInput(
        machine_type="triple_double_down_up_up",
        guide_rail_type="double_guide",
        wheel_sequence=["下", "上", "上"],
        first_wheel_side="lower",
        template_coordinate_system="section_xy_y_up",
        finished_spec="R30*R28*6*9.1*2.1",
        pre_grinding_spec="9.1*6(-0.01/-0.02)*2.25(+0.01/-0.01)",
        product_shape_after="tile_shape",
        product_shape_before="rectangular_block",
    )
    result = api.generate_design(api.GenerationRequest(design=dual_design), LOCAL_ADMIN)
    assert result["ok"] is True
    assert result["release_allowed"] is True
    assert result["storage_compacted"] is True
    assert "release_dwg" in result["files"]
    assert "release_dxf" not in result["files"]
    assert "debug_dxf" not in result["files"]

    task_dir = Path(result["task_directory"])
    assert not list(task_dir.rglob("*.dxf"))
    assert len(list(task_dir.rglob("*.dwg"))) == 1
    assert len(list(task_dir.rglob("*.png"))) == 1
    assert len(list(task_dir.rglob("*_report.json"))) == 1
    assert len(list(task_dir.rglob("*_dimension_definition_point_audit.json"))) == 1
