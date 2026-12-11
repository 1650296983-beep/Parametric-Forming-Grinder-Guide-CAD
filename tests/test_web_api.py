from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path

from fastapi import HTTPException
import pytest

import src.web_api as web_api
from src.auth import AuthenticatedUser, LOCAL_ADMIN, require_user
from src.dwg_converter import DwgConversionError, DwgConversionResult
from src.web_api import (
    BulkDeleteRequest,
    DesignInput,
    GenerationRequest,
    _task_file_payload,
    bulk_delete_tasks,
    delete_task,
    generate_design,
    get_task,
    list_machines,
    list_tasks,
    validate_design,
)
from src.web_task_repository import WebTaskRepository


def _call_asgi(
    method: str,
    path: str,
    *,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """Exercise FastAPI routes without adding an HTTP client test dependency."""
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

    asyncio.run(web_api.app(scope, receive, send))
    start = next(message for message in response_messages if message["type"] == "http.response.start")
    response_body = b"".join(
        message.get("body", b"")
        for message in response_messages
        if message["type"] == "http.response.body"
    )
    response_headers = {key.decode().lower(): value.decode() for key, value in start["headers"]}
    return start["status"], response_headers, response_body


def _triple_single_block_request() -> DesignInput:
    return DesignInput(
        machine_type="triple_single_down_up",
        guide_rail_type="single_guide",
        wheel_sequence=["下", "上"],
        first_wheel_side="lower",
        template_coordinate_system="section_xy_y_up",
        finished_spec="R9.6*8.6*42.6*2.1",
        pre_grinding_spec="42.6*8.6(-0.07/-0.09)*2.1(+0.01/-0.01)",
        product_shape_after="bread_shape",
        product_shape_before="rectangular_block",
        tolerance={
            "width_upper_deviation": -0.07,
            "width_lower_deviation": -0.09,
            "thickness_upper_deviation": 0.01,
            "thickness_lower_deviation": -0.01,
        },
    )


def test_failed_generator_uses_report_when_windowed_process_has_no_stderr(tmp_path, monkeypatch):
    import subprocess

    monkeypatch.setattr(web_api, "WEB_OUTPUT_ROOT", tmp_path)

    def rejected_generation(command, **kwargs):
        assert kwargs["encoding"] == "utf-8"
        assert kwargs["env"]["PYTHONIOENCODING"] == "utf-8"
        output_dir = Path(command[command.index("--output-dir") + 1])
        output_dir.mkdir(parents=True)
        (output_dir / "failed_report.json").write_text(json.dumps({
            "release_allowed": False,
            "dimension_definition_point_audit": {
                "point_tolerance": 0.01,
                "all_required_roles_pass": True,
                "dimensions": [{
                    "display_text": "6.85", "point_error": 2.903167,
                    "bound_to_geometry": False,
                }],
            },
        }), encoding="utf-8")
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="")

    monkeypatch.setattr(web_api.subprocess, "run", rejected_generation)
    result = generate_design(GenerationRequest(design=_triple_single_block_request()), user=LOCAL_ADMIN)

    assert result["ok"] is False
    assert result["release_allowed"] is False
    assert "6.85" in result["stderr"]
    assert "2.903167 mm" in result["stderr"]
    assert "0.01 mm" in result["stderr"]
    record = WebTaskRepository(tmp_path).get(result["task_id"])
    assert record.status == "failed"
    assert record.error == result["stderr"]


def _triple_double_tile_request() -> DesignInput:
    return DesignInput(
        machine_type="triple_double_down_up_up",
        guide_rail_type="double_guide",
        wheel_sequence=["下", "上", "上"],
        first_wheel_side="lower",
        template_coordinate_system="section_xy_y_up",
        finished_spec="R30*R28*17.4*23.5*3.95",
        pre_grinding_spec="23.5*17.4(+0/-0.02)*3.95(+0.02/-0.02)",
        product_shape_after="tile_shape",
        product_shape_before="rectangular_block",
    )


def test_web_api_lists_template_derived_machines() -> None:
    machines = list_machines()

    triple_single = next(machine for machine in machines if machine["id"] == "triple_single_down_up")
    assert triple_single["guide_length"] == 379.0
    assert triple_single["wheel_positions"] == ["下", "上"]


def test_web_api_calculates_from_existing_dual_spec_rules() -> None:
    result = validate_design(_triple_single_block_request())

    assert result["decision"]["groove_profile"] == "rectangular_groove"
    assert result["derived"]["slot_width"] == 8.56
    assert result["derived"]["guide_thickness"] == 2.22
    assert result["release_ready"] is False


def test_web_api_calculates_dual_guide_with_centralized_profile_rule() -> None:
    result = validate_design(_triple_double_tile_request())

    assert result["machine"]["supported_by_web_generation"] is True
    assert result["decision"]["groove_profile"] == "flat_arc_groove"
    assert result["decision"]["guide_profile_source"] == "finished_product_big_r_with_pre_grinding_block"
    assert result["derived"]["slot_width"] == 17.43


def test_web_api_generates_release_gated_dual_guide_artifacts(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(web_api, "WEB_OUTPUT_ROOT", tmp_path)
    monkeypatch.setattr(web_api, "dwg_conversion_available", lambda: False)

    result = generate_design(GenerationRequest(design=_triple_double_tile_request()))

    assert result["ok"] is True
    assert result["release_allowed"] is True
    assert result["report"]["checks"]["synchronized_parameters"] is True
    assert result["report"]["dimension_definition_point_audit"]["release_allowed"] is True
    assert result["files"]["release_dxf"]["name"] == (
        "R30×R28×17.4×23.5×3.95（R30.00×17.43×4.07）三头机双导轨（下上上）.dxf"
    )
    assert Path(result["report"]["paths"]["release_dxf"]).is_file()
    assert Path(result["report"]["paths"]["preview_png"]).is_file()
    task_status = json.loads((tmp_path / result["task_id"] / "task_status.json").read_text(encoding="utf-8"))
    assert task_status["status"] == "passed"


def test_task_history_reconstructs_legacy_tasks_and_exposes_details(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(web_api, "WEB_OUTPUT_ROOT", tmp_path)
    user = AuthenticatedUser(username="admin", role="administrator")
    passed_dir = tmp_path / "abc123def456"
    failed_dir = tmp_path / "def456abc123"
    passed_artifacts = passed_dir / "artifacts"
    passed_artifacts.mkdir(parents=True)
    failed_dir.mkdir(parents=True)
    design = _triple_single_block_request().model_dump()
    (passed_dir / "input.json").write_text(json.dumps(design), encoding="utf-8")
    (failed_dir / "input.json").write_text(json.dumps(design), encoding="utf-8")
    release = passed_artifacts / "guide.dxf"
    preview = passed_artifacts / "guide.png"
    release.write_bytes(b"release")
    preview.write_bytes(b"preview")
    report = {
        "release_allowed": True,
        "machine": {"machine_id": "triple_single_down_up", "machine_name": "三头机单导轨（下上）"},
        "input_rule": {"groove_profile": "rectangular_groove"},
        "process_parameters": {
            "slot_width": {"slot_width": 8.56},
            "guide_thickness": {"result": 2.22},
        },
        "inspection": {"release_allowed": True},
        "dimension_definition_point_audit": {"release_allowed": True},
        "paths": {"release_dxf": str(release), "preview_png": str(preview)},
        "workflow": ["read_config", "promote_release_dxf_after_validation"],
    }
    (passed_artifacts / "guide_report.json").write_text(json.dumps(report), encoding="utf-8")

    result = list_tasks(limit=100, user=user)

    assert result["metrics"] == {"total": 2, "today": 2, "passed": 1, "failed": 1, "running": 0}
    passed = next(item for item in result["items"] if item["task_id"] == "abc123def456")
    failed = next(item for item in result["items"] if item["task_id"] == "def456abc123")
    assert passed["derived"] == {
        "slot_width": 8.56,
        "guide_thickness": 2.22,
        "groove_profile": "rectangular_groove",
    }
    assert passed["files"]["release_dxf"]["name"] == "guide.dxf"
    assert passed["can_delete"] is True
    assert failed["status"] == "failed"
    assert "report.json" in failed["error"]

    detail = get_task("abc123def456", user=user)
    assert detail["input"]["finished_spec"] == design["finished_spec"]
    assert detail["audit"]["inspection_passed"] is True
    assert detail["audit"]["dimension_points_passed"] is True


def test_task_repository_persists_failure_reason(tmp_path: Path) -> None:
    task_dir = tmp_path / "abc123def456"
    task_dir.mkdir()
    (task_dir / "input.json").write_text(json.dumps(_triple_single_block_request().model_dump()), encoding="utf-8")
    repository = WebTaskRepository(tmp_path)
    repository.initialize(task_dir, task_id=task_dir.name, created_by="operator")
    repository.finish(task_dir, status="failed", error="尺寸定义点审计未通过")

    record = repository.get(task_dir.name)

    assert record is not None
    assert record.status == "failed"
    assert record.error == "尺寸定义点审计未通过"
    assert record.created_by == "operator"


def test_task_repository_deletes_only_expired_completed_tasks(tmp_path: Path) -> None:
    now = datetime(2026, 7, 15, tzinfo=timezone.utc)
    repository = WebTaskRepository(tmp_path)
    for task_id, created_at, task_status in (
        ("oldpassed001", "2026-06-14T00:00:00+00:00", "passed"),
        ("newpassed001", "2026-06-16T00:00:00+00:00", "passed"),
        ("oldrunning01", "2026-06-01T00:00:00+00:00", "running"),
    ):
        task_dir = tmp_path / task_id
        task_dir.mkdir()
        (task_dir / "input.json").write_text(json.dumps(_triple_single_block_request().model_dump()), encoding="utf-8")
        (task_dir / "task_status.json").write_text(
            json.dumps({
                "task_id": task_id,
                "status": task_status,
                "created_at": created_at,
                "updated_at": created_at,
                "created_by": "admin",
                "error": None,
            }),
            encoding="utf-8",
        )

    deleted = repository.delete_expired(30, now=now)

    assert deleted == ["oldpassed001"]
    assert not (tmp_path / "oldpassed001").exists()
    assert (tmp_path / "newpassed001").is_dir()
    assert (tmp_path / "oldrunning01").is_dir()


def test_local_administrator_can_delete_owned_legacy_and_other_users_tasks(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(web_api, "WEB_OUTPUT_ROOT", tmp_path)
    repository = WebTaskRepository(tmp_path)
    for task_id, owner in (
        ("abc123def456", "operator"),
        ("def456abc123", "other-operator"),
        ("legacy123456", None),
    ):
        task_dir = tmp_path / task_id
        task_dir.mkdir()
        (task_dir / "input.json").write_text(
            json.dumps(_triple_single_block_request().model_dump()),
            encoding="utf-8",
        )
        if owner is not None:
            repository.initialize(task_dir, task_id=task_id, created_by=owner)
            repository.finish(task_dir, status="passed")

    result = delete_task("abc123def456", user=LOCAL_ADMIN)
    assert result == {"task_id": "abc123def456", "status": "deleted"}
    assert not (tmp_path / "abc123def456").exists()

    for task_id in ("def456abc123", "legacy123456"):
        assert delete_task(task_id, user=LOCAL_ADMIN) == {"task_id": task_id, "status": "deleted"}
        assert not (tmp_path / task_id).exists()


def test_bulk_delete_returns_deleted_and_skipped_tasks(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(web_api, "WEB_OUTPUT_ROOT", tmp_path)
    repository = WebTaskRepository(tmp_path)
    for task_id, owner, task_status in (
        ("owned1234567", "operator", "passed"),
        ("other1234567", "other-operator", "passed"),
        ("running12345", "operator", "running"),
    ):
        task_dir = tmp_path / task_id
        task_dir.mkdir()
        (task_dir / "input.json").write_text(
            json.dumps(_triple_single_block_request().model_dump()),
            encoding="utf-8",
        )
        repository.initialize(task_dir, task_id=task_id, created_by=owner)
        if task_status == "passed":
            repository.finish(task_dir, status="passed")

    result = bulk_delete_tasks(
        BulkDeleteRequest(
            task_ids=["owned1234567", "other1234567", "running12345", "missing12345"]
        ),
        user=LOCAL_ADMIN,
    )

    assert result["deleted"] == ["owned1234567", "other1234567"]
    assert [item["task_id"] for item in result["skipped"]] == [
        "running12345",
        "missing12345",
    ]
    assert not (tmp_path / "owned1234567").exists()
    assert not (tmp_path / "other1234567").exists()
    assert (tmp_path / "running12345").is_dir()


def test_task_file_payload_only_exposes_generated_task_files(tmp_path: Path) -> None:
    task_dir = tmp_path / "abc123def456"
    preview = task_dir / "artifacts" / "preview" / "guide.png"
    report = task_dir / "artifacts" / "reports" / "guide_report.json"
    preview.parent.mkdir(parents=True)
    report.parent.mkdir(parents=True)
    preview.write_bytes(b"preview")
    report.write_text("{}", encoding="utf-8")

    payload = _task_file_payload(
        "abc123def456",
        task_dir,
        {"paths": {"preview_png": str(preview)}},
    )

    assert payload["preview_png"]["url"].endswith("/artifacts/preview/guide.png")
    assert payload["preview_png"]["relative_path"] == "artifacts/preview/guide.png"
    assert payload["preview_png"]["can_open"] is True
    assert payload["report_json"]["name"] == "guide_report.json"


def test_open_task_file_uses_authorized_local_artifact(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(web_api, "WEB_OUTPUT_ROOT", tmp_path)
    task_root = tmp_path / "abc123def456"
    task_dir = task_root / "artifacts" / "dxf"
    task_dir.mkdir(parents=True)
    release = task_dir / "guide.dxf"
    release.write_bytes(b"release")
    (task_root / "input.json").write_text(
        json.dumps(_triple_single_block_request().model_dump()),
        encoding="utf-8",
    )
    repository = WebTaskRepository(tmp_path)
    repository.initialize(task_root, task_id="abc123def456", created_by="local-admin")
    repository.finish(task_root, status="passed")
    opened: list[Path] = []
    monkeypatch.setattr(web_api, "_launch_local_file", opened.append)

    status, _, body = _call_asgi(
        "POST",
        "/api/tasks/abc123def456/open",
        body=json.dumps(
            {"relative_path": "artifacts/dxf/guide.dxf"}
        ).encode(),
        headers={"content-type": "application/json"},
    )

    assert status == 200
    assert json.loads(body)["status"] == "opened"
    assert opened == [release.resolve()]


def test_open_task_file_rejects_path_outside_task(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(web_api, "WEB_OUTPUT_ROOT", tmp_path)
    outside = tmp_path / "outside.dxf"
    outside.write_bytes(b"outside")

    status, _, _ = _call_asgi(
        "POST",
        "/api/tasks/abc123def456/open",
        body=json.dumps({"relative_path": "../outside.dxf"}).encode(),
        headers={"content-type": "application/json"},
    )

    assert status == 404


def test_dwg_export_report_includes_reopen_entity_audit(tmp_path: Path, monkeypatch) -> None:
    release_dxf = tmp_path / "guide.dxf"
    release_dwg = tmp_path / "guide.dwg"
    release_dxf.write_text("DXF", encoding="utf-8")
    release_dwg.write_bytes(b"AC1021verified")
    report = {
        "release_allowed": True,
        "paths": {"release_dxf": str(release_dxf)},
    }
    monkeypatch.setattr(web_api, "dwg_conversion_available", lambda: True)
    monkeypatch.setattr(
        web_api,
        "convert_release_dxf_to_autocad_2007_dwg_with_audit",
        lambda *_args, **_kwargs: DwgConversionResult(
            path=release_dwg,
            source_modelspace_entity_count=124,
            dwg_modelspace_entity_count=124,
            release_dxf_version="AC1032",
            conversion_dxf_version="AC1027",
            release_modelspace_entity_count=119,
            compatibility_mode=True,
            expanded_proxy_graphic_entity_count=35,
            autocad_version="2014",
            core_console_path=r"C:\Program Files\Autodesk\AutoCAD 2014\AcCoreConsole.exe",
        ),
    )

    web_api._add_autocad_2007_dwg_export(report)

    assert report["paths"]["release_dwg"] == str(release_dwg)
    assert report["dwg_export"]["generated"] is True
    assert report["dwg_export"]["source_modelspace_entity_count"] == 124
    assert report["dwg_export"]["dwg_modelspace_entity_count"] == 124
    assert report["dwg_export"]["modelspace_entity_count_matches"] is True
    assert report["dwg_export"]["release_dxf_version"] == "AC1032"
    assert report["dwg_export"]["conversion_dxf_version"] == "AC1027"
    assert report["dwg_export"]["release_modelspace_entity_count"] == 119
    assert report["dwg_export"]["legacy_dxf_compatibility_mode"] is True
    assert report["dwg_export"]["expanded_proxy_graphic_entity_count"] == 35
    assert report["dwg_export"]["autocad_version"] == "2014"
    assert report["dwg_export"]["core_console_path"].endswith("AcCoreConsole.exe")


def test_failed_dwg_audit_removes_stale_download_path(tmp_path: Path, monkeypatch) -> None:
    release_dxf = tmp_path / "guide.dxf"
    release_dxf.write_text("DXF", encoding="utf-8")
    report = {
        "release_allowed": True,
        "paths": {
            "release_dxf": str(release_dxf),
            "release_dwg": str(tmp_path / "stale.dwg"),
        },
    }
    monkeypatch.setattr(web_api, "dwg_conversion_available", lambda: True)

    def reject_blank(*_args: object, **_kwargs: object) -> DwgConversionResult:
        raise DwgConversionError("DWG 模型空间没有实体，已判定为空白图纸并拒绝输出。")

    monkeypatch.setattr(
        web_api,
        "convert_release_dxf_to_autocad_2007_dwg_with_audit",
        reject_blank,
    )

    web_api._add_autocad_2007_dwg_export(report)

    assert "release_dwg" not in report["paths"]
    assert report["dwg_export"]["generated"] is False
    assert "空白图纸" in report["dwg_export"]["error"]


def test_unexpected_dwg_export_error_keeps_release_dxf(tmp_path: Path, monkeypatch) -> None:
    release_dxf = tmp_path / "guide.dxf"
    release_dxf.write_text("DXF", encoding="utf-8")
    report = {
        "release_allowed": True,
        "paths": {"release_dxf": str(release_dxf)},
    }
    monkeypatch.setattr(web_api, "dwg_conversion_available", lambda: True)

    def explode(*_args: object, **_kwargs: object) -> DwgConversionResult:
        raise LookupError("unknown encoding: ascii")

    monkeypatch.setattr(
        web_api,
        "convert_release_dxf_to_autocad_2007_dwg_with_audit",
        explode,
    )

    web_api._add_autocad_2007_dwg_export(report)

    assert report["release_allowed"] is True
    assert "release_dwg" not in report["paths"]
    assert report["dwg_export"]["generated"] is False
    assert report["dwg_export"]["error"] == "DXF 已通过校验，但 DWG 转换遇到异常：unknown encoding: ascii"


def test_local_administrator_file_payload_exposes_audit_artifacts(tmp_path: Path) -> None:
    task_dir = tmp_path / "abc123def456"
    dxf_dir = task_dir / "artifacts" / "dxf"
    preview_dir = task_dir / "artifacts" / "preview"
    report_dir = task_dir / "artifacts" / "reports"
    dxf_dir.mkdir(parents=True)
    preview_dir.mkdir(parents=True)
    report_dir.mkdir(parents=True)
    release = dxf_dir / "guide.dxf"
    debug = dxf_dir / "guide（调试）.dxf"
    preview = preview_dir / "guide.png"
    audit = report_dir / "guide_dimension_definition_point_audit.json"
    release.write_bytes(b"release")
    debug.write_bytes(b"debug")
    preview.write_bytes(b"preview")
    audit.write_text("{}", encoding="utf-8")
    report = {"paths": {"release_dxf": str(release), "debug_dxf": str(debug), "preview_png": str(preview)}}

    payload = _task_file_payload(
        "abc123def456",
        task_dir,
        report,
        user=LOCAL_ADMIN,
    )

    assert set(payload) == {"release_dxf", "debug_dxf", "preview_png", "dimension_audit"}
    assert payload["release_dxf"]["name"] == "guide.dxf"


def test_local_identity_is_always_administrator() -> None:
    assert require_user(object()) == LOCAL_ADMIN
    assert LOCAL_ADMIN.is_administrator is True


def test_http_api_uses_local_administrator_without_login(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(web_api, "WEB_OUTPUT_ROOT", tmp_path)
    task_root = tmp_path / "abc123def456"
    task_dir = task_root / "artifacts"
    dxf_dir = task_dir / "dxf"
    preview_dir = task_dir / "preview"
    report_dir = task_dir / "reports"
    dxf_dir.mkdir(parents=True)
    preview_dir.mkdir(parents=True)
    report_dir.mkdir(parents=True)
    release = dxf_dir / "guide.dxf"
    debug = dxf_dir / "guide-debug.dxf"
    preview = preview_dir / "guide.png"
    release.write_bytes(b"release")
    debug.write_bytes(b"debug")
    preview.write_bytes(b"preview")
    (task_root / "input.json").write_text(
        json.dumps(_triple_single_block_request().model_dump()),
        encoding="utf-8",
    )
    (report_dir / "guide_report.json").write_text(
        json.dumps(
            {
                "release_allowed": True,
                "paths": {"release_dxf": str(release), "preview_png": str(preview)},
            }
        ),
        encoding="utf-8",
    )

    me_status, _, me_body = _call_asgi("GET", "/api/auth/me")
    machine_status, _, _ = _call_asgi("GET", "/api/machines")
    release_status, _, _ = _call_asgi(
        "GET", "/api/tasks/abc123def456/files/artifacts/dxf/guide.dxf"
    )
    debug_status, _, _ = _call_asgi(
        "GET", "/api/tasks/abc123def456/files/artifacts/dxf/guide-debug.dxf"
    )

    assert me_status == 200
    assert json.loads(me_body) == {"username": "local-admin", "role": "administrator"}
    assert machine_status == 200
    assert release_status == 200
    assert debug_status == 200


def test_resolve_task_file_blocks_release_when_record_missing_or_unverified(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(web_api, "WEB_OUTPUT_ROOT", tmp_path)
    task_root = tmp_path / "abc123def456"
    dxf_dir = task_root / "artifacts" / "dxf"
    dxf_dir.mkdir(parents=True)
    (dxf_dir / "guide.dxf").write_bytes(b"unverified")
    (dxf_dir / "guide.dwg").write_bytes(b"unverified")
    (dxf_dir / "guide-debug.dxf").write_bytes(b"debug")

    # No input.json => repository.get() returns None => formal DXF/DWG MUST be blocked.
    for path in ("artifacts/dxf/guide.dxf", "artifacts/dxf/guide.dwg"):
        status, _, _ = _call_asgi("GET", f"/api/tasks/abc123def456/files/{path}")
        assert status == 404
    debug_status, _, _ = _call_asgi(
        "GET", "/api/tasks/abc123def456/files/artifacts/dxf/guide-debug.dxf"
    )
    assert debug_status == 200


def test_machine_config_rejects_path_traversal_without_leaking_host_path() -> None:
    from src.machine_config import load_machine_config

    for bad_id in ("../secret", "/etc/passwd", "triple_single_down_up/..", "BAD_UPPER"):
        with pytest.raises(ValueError):
            load_machine_config(bad_id)

    with pytest.raises(FileNotFoundError) as missing:
        load_machine_config("nonexistent_machine_xyz")
    assert "/" not in str(missing.value)
    assert "\\" not in str(missing.value)

    bad_design = _triple_single_block_request().model_copy(
        update={"machine_type": "../../etc/passwd"}
    )
    with pytest.raises(HTTPException) as exc:
        validate_design(bad_design, include_scene=False)
    assert exc.value.status_code == 404
    assert str(web_api.TEMPLATE_ROOT) not in str(exc.value.detail)


def test_symlinked_output_root_url_encoding_and_migrated_fallback(
    tmp_path: Path,
) -> None:
    real_root = tmp_path / "real_root"
    link_root = tmp_path / "link_root"
    real_root.mkdir()
    try:
        link_root.symlink_to(real_root, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        link_root = real_root

    task_dir = link_root / "abc123def456"
    dxf_dir = task_dir / "artifacts" / "dxf"
    preview_dir = task_dir / "artifacts" / "preview"
    dxf_dir.mkdir(parents=True)
    preview_dir.mkdir(parents=True)
    special_dxf = dxf_dir / "R10#1%2 guide.dxf"
    preview = preview_dir / "R10#1%2 guide.png"
    special_dxf.write_bytes(b"dxf")
    preview.write_bytes(b"png")

    # Simulate both a symlinked task_dir AND a legacy report with stale absolute paths.
    report = {
        "release_allowed": True,
        "paths": {
            "release_dxf": str(Path("/legacy/old_root/abc123def456/artifacts/dxf/R10#1%2 guide.dxf")),
            "preview_png": str(preview.resolve()),
        },
    }
    files = _task_file_payload("abc123def456", task_dir, report)
    preview_payload = web_api._task_preview_payload("abc123def456", task_dir, report)

    assert files["release_dxf"]["relative_path"] == "artifacts/dxf/R10#1%2 guide.dxf"
    assert "%23" in files["release_dxf"]["url"]
    assert "%25" in files["release_dxf"]["url"]
    assert "%20" in files["release_dxf"]["url"]
    assert preview_payload is not None
    assert "%23" in preview_payload["url"]
    assert "%20" in preview_payload["url"]

    # Verify '?' percent-encoding without creating an NTFS-illegal '?' filename on Windows.
    encoded_query_url = web_api._build_task_file_url(
        "abc123def456", "artifacts/dxf/R10#1%2?guide.dxf"
    )
    assert "%23" in encoded_query_url
    assert "%25" in encoded_query_url
    assert "%3F" in encoded_query_url


def test_csrf_and_shutdown_token_protect_mutating_and_shutdown_routes(
    monkeypatch,
) -> None:
    stopped = {"called": False}
    monkeypatch.setattr(
        web_api.app.state,
        "request_desktop_shutdown",
        lambda: stopped.__setitem__("called", True),
        raising=False,
    )
    monkeypatch.setenv("CAD_DESKTOP_SHUTDOWN_TOKEN", "secret-token-123")

    # Cross-origin and cross-site browser requests are rejected with 403.
    for bad_headers in (
        {"origin": "https://evil.example"},
        {"origin": "null"},
        {"sec-fetch-site": "cross-site"},
        {"referer": "https://evil.example/page"},
    ):
        status, _, _ = _call_asgi("POST", "/api/desktop/shutdown", headers=bad_headers)
        assert status == 403
        bulk_status, _, _ = _call_asgi(
            "POST",
            "/api/tasks/bulk-delete",
            body=json.dumps({"task_ids": ["abc123def456"]}).encode(),
            headers={"content-type": "application/json", **bad_headers},
        )
        assert bulk_status == 403

    # Missing or wrong shutdown token is rejected even without Origin.
    status_no_token, _, _ = _call_asgi("POST", "/api/desktop/shutdown")
    assert status_no_token == 403
    status_wrong_token, _, _ = _call_asgi(
        "POST",
        "/api/desktop/shutdown",
        headers={"x-cad-shutdown-token": "wrong"},
    )
    assert status_wrong_token == 403
    assert stopped["called"] is False

    # Trusted Tauri origin + Sec-Fetch-Site: cross-site + valid token succeeds.
    status_ok, _, body_ok = _call_asgi(
        "POST",
        "/api/desktop/shutdown",
        headers={
            "origin": "http://tauri.localhost",
            "sec-fetch-site": "cross-site",
            "x-cad-shutdown-token": "secret-token-123",
        },
    )
    assert status_ok == 200
    assert json.loads(body_ok) == {"status": "stopping"}
    assert stopped["called"] is True


def test_validate_design_include_scene_false_and_relief_count(monkeypatch) -> None:
    monkeypatch.setattr(
        web_api,
        "preview_scene",
        lambda *_args, **_kwargs: pytest.fail("preview_scene must not run when include_scene=False"),
    )
    result = validate_design(_triple_single_block_request(), include_scene=False)

    assert result["scene"] is None
    assert result["derived"]["relief_count"] == 4
    assert result["derived"]["slot_width"] == 8.56


def test_put_settings_checks_posix_executable_bit(tmp_path: Path, monkeypatch) -> None:
    if web_api.sys.platform == "win32":
        pytest.skip("POSIX executable bit check")
    monkeypatch.setenv("CAD_DESKTOP_MODE", "1")
    monkeypatch.setenv("CAD_APP_DATA_ROOT", str(tmp_path))
    non_exec = tmp_path / "AcCoreConsole"
    non_exec.write_text("#!/bin/sh\n", encoding="utf-8")
    non_exec.chmod(0o644)

    with pytest.raises(HTTPException) as exc:
        web_api.update_desktop_settings(
            web_api.DesktopSettingsUpdate(autocad_core_console=str(non_exec))
        )
    assert exc.value.status_code == 422

    non_exec.chmod(0o755)
    updated = web_api.update_desktop_settings(
        web_api.DesktopSettingsUpdate(autocad_core_console=str(non_exec))
    )
    assert updated["autocad_core_console"] == str(non_exec)


def test_dual_guide_task_detail_normalizes_audit_and_summary(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(web_api, "WEB_OUTPUT_ROOT", tmp_path)
    task_root = tmp_path / "dual12345678"
    artifacts = task_root / "artifacts"
    artifacts.mkdir(parents=True)
    release = artifacts / "dual.dxf"
    release.write_bytes(b"release")
    (task_root / "input.json").write_text(
        json.dumps(_triple_double_tile_request().model_dump()),
        encoding="utf-8",
    )
    (artifacts / "dual_report.json").write_text(
        json.dumps(
            {
                "machine_id": "triple_double_down_up_up",
                "machine_name": "三头机双导轨（下上上）",
                "release_allowed": True,
                "paths": {"release_dxf": str(release)},
                "shared_parameters": {"slot_width": 17.43, "guide_thickness": 4.07},
                "section_contour_closure_audit": {"release_allowed": True},
                "dimension_definition_point_audit": {
                    "release_allowed": True,
                    "point_tolerance": 0.01,
                    "all_required_roles_pass": True,
                    "dimensions": [
                        {"display_text": "17.43", "point_error": 0.0005, "bound_to_geometry": True},
                        {"display_text": "4.07", "point_error": 0.0012, "bound_to_geometry": True},
                    ],
                },
                "checks": {
                    "synchronized_parameters": True,
                    "section_contours_are_closed": True,
                    "SIDE_DERIVED_release_lines_are_continuous": True,
                    "no_legacy_4p29_dimension": True,
                    "no_unexplained_1p80_dimension": True,
                    "release_hides_unqualified_product_thickness": True,
                    "all_release_dimensions_bound_to_geometry": True,
                    "all_required_dimension_roles_pass": True,
                },
                "dwg_export": {"generated": False, "converter_available": False, "error": "未安装"},
            }
        ),
        encoding="utf-8",
    )

    detail = get_task("dual12345678", user=LOCAL_ADMIN)
    assert detail["audit"]["release_allowed"] is True
    assert detail["audit"]["inspection_passed"] is True
    assert detail["audit"]["dimension_points_passed"] is True
    assert "promote_release_dxf_after_validation" in detail["audit"]["workflow"]
    assert detail["audit_summary"] == {
        "release_allowed": True,
        "contour_closed": True,
        "layers_clean": True,
        "dimensions_bound": True,
        "dimension_total": 2,
        "dimension_failed": 0,
        "max_point_error_mm": 0.0012,
        "failure_reasons": [],
    }
    assert detail["dwg_export"]["converter_available"] is False


def test_dual_guide_failure_extracts_reasons_and_exposes_only_diagnostic_files(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(web_api, "WEB_OUTPUT_ROOT", tmp_path)

    class FailingDualEngine:
        def __init__(self, _machine):
            pass

        def write_debug_release_and_report(self, _profile, _pre, output_dir, **_kwargs):
            output_dir.mkdir(parents=True, exist_ok=True)
            debug_dxf = output_dir / "dual（调试）.dxf"
            release_dxf = output_dir / "dual.dxf"
            report_json = output_dir / "dual_report.json"
            debug_dxf.write_bytes(b"debug")
            # Even if a rogue release file existed, failure response must never expose it.
            release_dxf.write_bytes(b"must-not-expose")
            report = {
                "release_allowed": False,
                "checks": {
                    "synchronized_parameters": True,
                    "section_contours_are_closed": False,
                },
                "dimension_definition_point_audit": {
                    "release_allowed": False,
                    "point_tolerance": 0.01,
                    "all_required_roles_pass": False,
                    "dimensions": [],
                },
            }
            report_json.write_text(json.dumps(report), encoding="utf-8")
            return {
                "debug_dxf": debug_dxf,
                "release_dxf": release_dxf,
                "report_json": report_json,
                "report": report,
            }

    monkeypatch.setattr(web_api, "DualGuideTemplateEngine", FailingDualEngine)
    result = generate_design(GenerationRequest(design=_triple_double_tile_request()), user=LOCAL_ADMIN)

    assert result["ok"] is False
    assert result["release_allowed"] is False
    assert "关键尺寸角色审计未通过" in result["stderr"]
    assert "debug_dxf" in result["files"]
    assert "report_json" in result["files"]
    assert "release_dxf" not in result["files"]
    assert "release_dwg" not in result["files"]
    assert result["audit_summary"]["contour_closed"] is False
    record = WebTaskRepository(tmp_path).get(result["task_id"])
    assert record is not None and record.status == "failed"


def test_single_guide_subprocess_timeout_marks_task_failed_and_passes_timeout(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import subprocess

    monkeypatch.setattr(web_api, "WEB_OUTPUT_ROOT", tmp_path)
    monkeypatch.setattr(
        web_api,
        "preview_scene",
        lambda *_args, **_kwargs: pytest.fail("generate_design must not build throwaway preview_scene"),
    )
    captured_kwargs: list[dict] = []

    def timed_out_run(command, **kwargs):
        captured_kwargs.append(kwargs)
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(web_api.subprocess, "run", timed_out_run)
    result = generate_design(GenerationRequest(design=_triple_single_block_request()), user=LOCAL_ADMIN)

    assert result["ok"] is False
    assert result["release_allowed"] is False
    assert "超时" in result["stderr"] or "超过" in result["stderr"]
    assert captured_kwargs[0]["timeout"] == web_api.GENERATION_SUBPROCESS_TIMEOUT_SECONDS
    record = WebTaskRepository(tmp_path).get(result["task_id"])
    assert record is not None and record.status == "failed"


def test_dwg_export_scans_autocad_once_when_unmocked(tmp_path: Path, monkeypatch) -> None:
    release_dxf = tmp_path / "guide.dxf"
    release_dwg = tmp_path / "guide.dwg"
    release_dxf.write_text("DXF", encoding="utf-8")
    release_dwg.write_bytes(b"AC1021ok")
    fake_console = tmp_path / "AcCoreConsole"
    fake_console.write_text("", encoding="utf-8")
    scan_count = {"count": 0}
    received_exec: list[Path | None] = []

    def fake_find():
        scan_count["count"] += 1
        return fake_console

    def fake_convert(_src, **kwargs):
        received_exec.append(kwargs.get("executable"))
        return DwgConversionResult(
            path=release_dwg,
            source_modelspace_entity_count=10,
            dwg_modelspace_entity_count=10,
        )

    monkeypatch.setattr(web_api, "find_autocad_core_console", fake_find)
    monkeypatch.setattr(web_api, "convert_release_dxf_to_autocad_2007_dwg_with_audit", fake_convert)

    report = {"release_allowed": True, "paths": {"release_dxf": str(release_dxf)}}
    web_api._add_autocad_2007_dwg_export(report)

    assert scan_count["count"] == 1
    assert received_exec == [fake_console]
    assert report["dwg_export"]["generated"] is True


def test_task_repository_sorts_by_utc_datetime_and_list_tasks_scans_once(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(web_api, "WEB_OUTPUT_ROOT", tmp_path)
    monkeypatch.setenv("CAD_TASK_RETENTION_DAYS", "30")
    design_payload = _triple_single_block_request().model_dump()
    # Note: "2026-07-15T10:00:00+08:00" is 02:00 UTC, which is EARLIER than "2026-07-15T05:00:00Z",
    # even though lexicographically "10" > "05".
    for task_id, created_at in (
        ("earlier00001", "2026-07-15T10:00:00+08:00"),
        ("later0000002", "2026-07-15T05:00:00Z"),
    ):
        d = tmp_path / task_id
        d.mkdir()
        (d / "input.json").write_text(json.dumps(design_payload), encoding="utf-8")
        (d / "task_status.json").write_text(
            json.dumps(
                {
                    "task_id": task_id,
                    "status": "passed",
                    "created_at": created_at,
                    "updated_at": created_at,
                    "created_by": "admin",
                    "error": None,
                }
            ),
            encoding="utf-8",
        )

    ordered = WebTaskRepository(tmp_path).list()
    assert [r.task_id for r in ordered] == ["later0000002", "earlier00001"]

    list_calls = {"count": 0}
    real_list = WebTaskRepository.list

    def counting_list(self):
        list_calls["count"] += 1
        return real_list(self)

    monkeypatch.setattr(WebTaskRepository, "list", counting_list)
    list_tasks(limit=100, user=LOCAL_ADMIN)
    assert list_calls["count"] == 1
