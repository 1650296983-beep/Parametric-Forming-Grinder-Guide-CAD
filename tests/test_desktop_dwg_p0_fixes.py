from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import re
import shutil
import sys
import tomllib
import xml.etree.ElementTree as ET

import ezdxf
import pytest

from desktop import runtime_paths
import src.dwg_converter as dwg_converter
import src.web_api as web_api
from src.auth import LOCAL_ADMIN
from src.dwg_converter import DwgConversionResult
from src.web_task_repository import WebTaskRepository


ROOT = Path(__file__).resolve().parents[1]
_SHORT_TMP_RE = re.compile(r"^\.cadtmp\.\d+\.[0-9a-f]{12}\.tmp$")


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
        "headers": [
            (key.lower().encode(), value.encode())
            for key, value in (headers or {}).items()
        ],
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
    start = next(
        message for message in response_messages if message["type"] == "http.response.start"
    )
    response_body = b"".join(
        message.get("body", b"")
        for message in response_messages
        if message["type"] == "http.response.body"
    )
    response_headers = {
        key.decode().lower(): value.decode() for key, value in start["headers"]
    }
    return start["status"], response_headers, response_body


def _single_block_design() -> dict[str, object]:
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


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _create_generated_task_with_dwg(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[str, Path]:
    monkeypatch.setattr(web_api, "WEB_OUTPUT_ROOT", tmp_path)
    monkeypatch.setenv("CAD_STORAGE_MODE", "full")

    def fake_convert(source_dxf: Path, **_kwargs) -> DwgConversionResult:
        dwg_path = source_dxf.with_suffix(".dwg")
        dwg_path.write_bytes(b"AC1021" + source_dxf.read_bytes()[:64])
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

    monkeypatch.setattr(web_api, "dwg_conversion_available", lambda: True)
    monkeypatch.setattr(
        web_api,
        "convert_release_dxf_to_autocad_2007_dwg_with_audit",
        fake_convert,
    )
    result = web_api.generate_design(
        web_api.GenerationRequest(design=web_api.DesignInput(**_single_block_design())),
        user=LOCAL_ADMIN,
    )
    assert result["ok"] is True
    assert result["release_allowed"] is True
    task_id = result["task_id"]
    task_dir = tmp_path / task_id
    # Also write a generation_progress.json so progress sync is exercised.
    (task_dir / "generation_progress.json").write_text(
        json.dumps({"status": "passed", "result": {"task_id": task_id, "dimension_offsets": []}}),
        encoding="utf-8",
    )
    return task_id, task_dir


# ---------------------------------------------------------------------------
# P0 #7: Short Atomic Temp Filenames + Windows longPathAware manifest
# ---------------------------------------------------------------------------


def test_short_atomic_temp_filenames_handle_long_targets_without_enametoolong(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Build a 248-byte UTF-8 filename (previously overflowed 255B POSIX NAME_MAX
    # as soon as .{name}.{pid}.{tid}.{uuid4}.tmp was constructed).
    long_stem = "R23.57×R21.53×" + ("A" * 190)
    long_target = tmp_path / f"{long_stem}_dimension_definition_point_audit.json"
    assert 240 <= len(long_target.name.encode("utf-8")) <= 255

    observed_temps: list[Path] = []
    real_replace = runtime_paths.os.replace

    def spy_replace(src, dst):
        observed_temps.append(Path(src))
        return real_replace(src, dst)

    monkeypatch.setattr(runtime_paths.os, "replace", spy_replace)

    runtime_paths.atomic_write_text(long_target, '{"ok": true}')
    assert json.loads(long_target.read_text(encoding="utf-8")) == {"ok": True}

    staged_src = tmp_path / "staged.bin"
    staged_src.write_bytes(b"AC1021payload")
    long_dwg = tmp_path / f"{long_stem}_release_artifact_copy.dwg"
    web_api._atomic_copy_file(staged_src, long_dwg)
    assert long_dwg.read_bytes() == b"AC1021payload"

    long_dwg_2 = tmp_path / f"{long_stem}_dwg_converter_output.dwg"
    dwg_converter._atomic_copy_into_destination(staged_src, long_dwg_2)
    assert long_dwg_2.read_bytes() == b"AC1021payload"

    assert len(observed_temps) == 3
    for temp_path in observed_temps:
        assert temp_path.parent == tmp_path
        assert _SHORT_TMP_RE.match(temp_path.name), f"Temp name not compact: {temp_path.name}"
        assert len(temp_path.name) <= 36
        assert long_stem[:16] not in temp_path.name


def test_windows_manifest_enables_long_path_aware_and_preserves_common_controls() -> None:
    manifest_path = ROOT / "src-tauri" / "windows-app-manifest.xml"
    assert manifest_path.is_file()
    tree = ET.fromstring(manifest_path.read_text(encoding="utf-8"))
    long_path_nodes = [
        elem for elem in tree.iter() if elem.tag.endswith("longPathAware")
    ]
    assert len(long_path_nodes) == 1
    assert (long_path_nodes[0].text or "").strip().lower() == "true"

    identities = [
        elem.attrib.get("name")
        for elem in tree.iter()
        if elem.tag.endswith("assemblyIdentity")
    ]
    assert "Microsoft.Windows.Common-Controls" in identities

    build_rs = (ROOT / "src-tauri" / "build.rs").read_text(encoding="utf-8")
    assert 'include_str!("windows-app-manifest.xml")' in build_rs
    assert "WindowsAttributes::new()" in build_rs
    assert "app_manifest(" in build_rs


# ---------------------------------------------------------------------------
# P0 #8: Tauri CSP img-src allows blob:
# ---------------------------------------------------------------------------


def test_tauri_csp_allows_blob_in_img_src() -> None:
    config = json.loads((ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    csp = config["app"]["security"]["csp"]
    directives = {}
    for chunk in csp.split(";"):
        parts = chunk.strip().split()
        if parts:
            directives[parts[0]] = parts[1:]
    assert "img-src" in directives
    for required_source in ("'self'", "asset:", "http://127.0.0.1:*", "data:", "blob:"):
        assert required_source in directives["img-src"]


# ---------------------------------------------------------------------------
# P0 #9: Transactional Step-3 Layout Save + TemporaryDirectory cleanup
# ---------------------------------------------------------------------------


def test_layout_update_returns_409_when_dwg_locked_before_touching_dxf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id, task_dir = _create_generated_task_with_dwg(tmp_path, monkeypatch)
    before = _snapshot_tree(task_dir)

    attempted_targets: list[str] = []
    real_atomic_copy = web_api._atomic_copy_file

    def lock_dwg(source: Path, destination: Path) -> None:
        attempted_targets.append(destination.suffix.lower())
        if destination.suffix.lower() == ".dwg":
            raise PermissionError("locked by AutoCAD")
        real_atomic_copy(source, destination)

    monkeypatch.setattr(web_api, "_atomic_copy_file", lock_dwg)

    status, _, raw_body = _call_asgi(
        "POST",
        f"/api/tasks/{task_id}/dimension-layout",
        body=json.dumps({"dimension_offsets": []}).encode("utf-8"),
        headers={"content-type": "application/json"},
    )
    assert status == 409, raw_body.decode("utf-8", errors="replace")
    detail = json.loads(raw_body.decode("utf-8"))["detail"]
    assert "正式 DWG 文件正被 AutoCAD 或其他程序占用，请关闭图纸后重试" in detail
    # DWG must be attempted FIRST, before any DXF/PNG/JSON is touched.
    assert attempted_targets == [".dwg"]
    # Disk state must remain 100% untouched (no split-brain!).
    assert _snapshot_tree(task_dir) == before


def test_layout_update_rolls_back_dwg_if_dxf_is_locked_mid_promotion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id, task_dir = _create_generated_task_with_dwg(tmp_path, monkeypatch)
    before = _snapshot_tree(task_dir)

    real_atomic_copy = web_api._atomic_copy_file
    failed_once = {"flag": False}

    def fail_on_dxf(source: Path, destination: Path) -> None:
        if destination.suffix.lower() == ".dxf" and not failed_once["flag"]:
            failed_once["flag"] = True
            raise PermissionError("DXF locked by viewer")
        real_atomic_copy(source, destination)

    monkeypatch.setattr(web_api, "_atomic_copy_file", fail_on_dxf)

    status, _, raw_body = _call_asgi(
        "POST",
        f"/api/tasks/{task_id}/dimension-layout",
        body=json.dumps({"dimension_offsets": []}).encode("utf-8"),
        headers={"content-type": "application/json"},
    )
    assert status == 409, raw_body.decode("utf-8", errors="replace")
    assert failed_once["flag"] is True
    # DWG promoted before the DXF failure MUST be rolled back to original bytes!
    assert _snapshot_tree(task_dir) == before


def test_layout_update_uses_ignore_cleanup_errors_and_commits_metadata_before_temp_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id, task_dir = _create_generated_task_with_dwg(tmp_path, monkeypatch)
    real_tempdir = web_api.TemporaryDirectory
    observed: dict[str, object] = {}

    class SpyTemporaryDirectory:
        def __init__(self, *args, **kwargs):
            observed["ignore_cleanup_errors"] = kwargs.get("ignore_cleanup_errors")
            self._inner = real_tempdir(*args, **kwargs)

        def __enter__(self):
            return self._inner.__enter__()

        def __exit__(self, exc_type, exc, tb):
            # Both input.json and generation_progress.json must already be
            # persisted BEFORE the staging temp directory is cleaned up.
            saved_input = json.loads((task_dir / "input.json").read_text(encoding="utf-8"))
            saved_progress = json.loads(
                (task_dir / "generation_progress.json").read_text(encoding="utf-8")
            )
            observed["input_has_offsets_before_cleanup"] = "dimension_offsets" in saved_input
            observed["progress_has_scene_before_cleanup"] = "scene" in saved_progress
            return self._inner.__exit__(exc_type, exc, tb)

    monkeypatch.setattr(web_api, "TemporaryDirectory", SpyTemporaryDirectory)
    status, _, raw_body = _call_asgi(
        "POST",
        f"/api/tasks/{task_id}/dimension-layout",
        body=json.dumps({"dimension_offsets": []}).encode("utf-8"),
        headers={"content-type": "application/json"},
    )
    assert status == 200, raw_body.decode("utf-8", errors="replace")
    assert observed["ignore_cleanup_errors"] is True
    assert observed["input_has_offsets_before_cleanup"] is True
    assert observed["progress_has_scene_before_cleanup"] is True


# ---------------------------------------------------------------------------
# P1 #19: Repository Resilience, Lock Consistency & Pruning, generate_machine Retry
# ---------------------------------------------------------------------------


def test_repository_delete_and_prune_expired_survive_locked_task_on_windows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(web_api, "WEB_OUTPUT_ROOT", tmp_path)
    monkeypatch.setenv("CAD_TASK_RETENTION_DAYS", "30")
    monkeypatch.setattr("src.web_task_repository.time.sleep", lambda _d: None)

    for task_id, created_at in (
        ("lockedexp001", "2020-01-01T00:00:00+00:00"),
        ("freeexp00002", "2020-01-02T00:00:00+00:00"),
    ):
        d = tmp_path / task_id
        d.mkdir()
        (d / "input.json").write_text(json.dumps(_single_block_design()), encoding="utf-8")
        (d / "task_status.json").write_text(
            json.dumps(
                {
                    "task_id": task_id,
                    "status": "passed",
                    "created_at": created_at,
                    "updated_at": created_at,
                    "created_by": "local-admin",
                    "error": None,
                }
            ),
            encoding="utf-8",
        )

    real_rmtree = shutil.rmtree

    def locked_rmtree(path, *args, **kwargs):
        if Path(path).name == "lockedexp001":
            raise PermissionError("locked by AutoCAD")
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr("src.web_task_repository.shutil.rmtree", locked_rmtree)

    repo = WebTaskRepository(tmp_path)
    with caplog.at_level(logging.WARNING, logger="src.web_task_repository"):
        assert repo.delete("lockedexp001") is False
    assert "lockedexp001" in caplog.text

    # GET /api/tasks must NOT crash with HTTP 500 when an expired task is locked!
    status_list, _, body_list = _call_asgi("GET", "/api/tasks")
    assert status_list == 200
    items = json.loads(body_list.decode("utf-8"))["items"]
    assert [item["task_id"] for item in items] == ["lockedexp001"]
    assert not (tmp_path / "freeexp00002").exists()
    assert (tmp_path / "lockedexp001").is_dir()

    # _initialize_task must ALSO survive the locked expired task!
    new_task_id, new_task_dir, _ = web_api._initialize_task(
        web_api.DesignInput(**_single_block_design()),
        LOCAL_ADMIN,
        output_root=tmp_path,
    )
    assert new_task_dir.is_dir()
    assert new_task_id != "lockedexp001"

    # Explicit DELETE returns clean 409 instead of 500, and bulk-delete skips it cleanly.
    status_del, _, body_del = _call_asgi("DELETE", "/api/tasks/lockedexp001")
    assert status_del == 409
    assert "占用" in json.loads(body_del.decode("utf-8"))["detail"]

    bulk_res = web_api.bulk_delete_tasks(
        web_api.BulkDeleteRequest(task_ids=["lockedexp001"]),
        user=LOCAL_ADMIN,
    )
    assert bulk_res["deleted"] == []
    assert bulk_res["skipped"][0]["task_id"] == "lockedexp001"
    assert "占用" in bulk_res["skipped"][0]["reason"]


def test_layout_lock_guards_delete_and_storage_cleanup_and_prunes_stale_entries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(web_api, "WEB_OUTPUT_ROOT", tmp_path)
    task_id = "lockguard001"
    task_dir = tmp_path / task_id
    dxf_dir = task_dir / "artifacts" / "dxf"
    dxf_dir.mkdir(parents=True)
    (task_dir / "input.json").write_text(json.dumps(_single_block_design()), encoding="utf-8")
    (dxf_dir / "guide（调试）.dxf").write_bytes(b"D" * 1024)
    (dxf_dir / "guide.dxf").write_bytes(b"R" * 1024)
    (dxf_dir / "guide.dwg").write_bytes(b"AC1021" + b"\x00" * 5000)
    (task_dir / "artifacts" / "guide_report.json").write_text(
        json.dumps(
            {
                "release_allowed": True,
                "paths": {
                    "debug_dxf": str(dxf_dir / "guide（调试）.dxf"),
                    "release_dxf": str(dxf_dir / "guide.dxf"),
                    "release_dwg": str(dxf_dir / "guide.dwg"),
                },
                "dwg_export": {"generated": True},
            }
        ),
        encoding="utf-8",
    )
    repo = WebTaskRepository(tmp_path)
    repo.initialize(task_dir, task_id=task_id, created_by="local-admin")
    repo.finish(task_dir, status="passed")

    key = (str(tmp_path.resolve()), task_id)
    # Simulate an active layout update holding the task mutation lock.
    with web_api._task_mutation_lock(tmp_path, task_id, blocking=True) as acquired:
        assert acquired is True
        assert key in web_api._LAYOUT_UPDATE_LOCKS

        # Deleting while locked must return 409.
        del_status, _, _ = _call_asgi("DELETE", f"/api/tasks/{task_id}")
        assert del_status == 409

        # Storage cleanup must skip the locked task without deleting its DXFs.
        cleanup = web_api.cleanup_storage()
        assert cleanup["files_removed"] == 0
        assert (dxf_dir / "guide.dxf").is_file()
        assert (dxf_dir / "guide（调试）.dxf").is_file()

    # After lock release, stale entry is pruned.
    assert key not in web_api._LAYOUT_UPDATE_LOCKS

    # Even if a lock entry was created explicitly, delete_task prunes it cleanly.
    web_api._LAYOUT_UPDATE_LOCKS[key] = web_api.Lock()
    del_ok_status, _, _ = _call_asgi("DELETE", f"/api/tasks/{task_id}")
    assert del_ok_status == 200
    assert key not in web_api._LAYOUT_UPDATE_LOCKS


def test_replace_with_retry_and_generate_machine_promotion_resilience(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src = tmp_path / "candidate.dxf"
    dst = tmp_path / "release.dxf"
    src.write_text("NEW", encoding="utf-8")
    dst.write_text("OLD", encoding="utf-8")

    real_replace = runtime_paths.os.replace
    attempts = {"count": 0}

    def flaky_replace(a, b):
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise PermissionError("transient AV lock")
        return real_replace(a, b)

    monkeypatch.setattr(runtime_paths.os, "replace", flaky_replace)
    monkeypatch.setattr(runtime_paths.time, "sleep", lambda _d: None)
    runtime_paths.replace_with_retry(src, dst)

    assert attempts["count"] == 3
    assert dst.read_text(encoding="utf-8") == "NEW"
    assert not src.exists()

    gen_source = (ROOT / "src" / "generate_machine.py").read_text(encoding="utf-8")
    assert "replace_with_retry(release_candidate_dxf, release_dxf)" in gen_source
    assert "atomic_write_text(\n            report_json," in gen_source


# ---------------------------------------------------------------------------
# P0 #10 + P1 #20: Compatible DXF fidelity + _.QUIT _Y hang fix
# ---------------------------------------------------------------------------


def test_modelspace_audit_script_exits_with_quit_yes() -> None:
    script = dwg_converter._modelspace_audit_script("audit_count.txt")
    lines = [line.strip() for line in script.splitlines() if line.strip()]
    assert lines[-2:] == ["_.QUIT", "_Y"]


@pytest.mark.parametrize("target_version", ("AC1027", "AC1021"))
@pytest.mark.parametrize(
    "template_rel",
    (
        "templates/bed_618/section_template.dxf",
        "templates/triple_single_down_up/section_template.dxf",
        "templates/triple_double_up_up_up/full_template.dxf",
    ),
)
def test_compatible_dxf_preserves_styles_headers_vport_region_and_polyline_vertices(
    tmp_path: Path,
    target_version: str,
    template_rel: str,
) -> None:
    src_path = ROOT / template_rel
    src_doc = ezdxf.readfile(src_path)
    out_path = tmp_path / f"{src_path.parent.name}_{target_version}.dxf"

    staged_count, expanded_count = dwg_converter._write_compatible_dxf(
        src_doc,
        out_path,
        target_version,
    )
    assert staged_count > 0
    rt = ezdxf.readfile(out_path)

    # 1. Exact version and zero injected ~24 OpenSans/Liberation TTF styles.
    assert str(rt.dxfversion) == target_version
    style_names = [style.dxf.name for style in rt.styles]
    assert not any("OpenSans" in name or "Liberation" in name for name in style_names)

    # 2. Standard style preserves template SHX bigfont (isocp.shx + hztxt.shx).
    std_style = rt.styles.get("Standard")
    assert std_style.dxf.font == "isocp.shx"
    assert std_style.dxf.bigfont == "hztxt.shx"

    # 3. Critical headers preserved ($LTSCALE, $DWGCODEPAGE, $DIMSTYLE, $TEXTSTYLE, etc.).
    assert rt.header["$LTSCALE"] == pytest.approx(10.0)
    assert rt.header["$CELTSCALE"] == pytest.approx(1.0)
    assert rt.header["$PSLTSCALE"] == 1
    assert rt.header["$DWGCODEPAGE"] == "ANSI_936"
    assert rt.header["$INSUNITS"] == src_doc.header["$INSUNITS"]
    assert rt.header["$MEASUREMENT"] == src_doc.header["$MEASUREMENT"]
    assert rt.header["$DIMSTYLE"] == src_doc.header["$DIMSTYLE"]
    assert rt.header["$TEXTSTYLE"] == src_doc.header["$TEXTSTYLE"]

    # 4. *Active VPORT framing preserved from source template (not reset to 0,0 / h=1000).
    src_vp = src_doc.viewports.get_config("*Active")[0]
    rt_vp = rt.viewports.get_config("*Active")[0]
    assert rt_vp.dxf.center.x == pytest.approx(src_vp.dxf.center.x, abs=1e-3)
    assert rt_vp.dxf.center.y == pytest.approx(src_vp.dxf.center.y, abs=1e-3)
    assert rt_vp.dxf.height == pytest.approx(src_vp.dxf.height, abs=1e-3)

    # 5. Every 2D/3D POLYLINE vertex inherits owner color & layer (prevents AcDb2dVertex AUDIT errors).
    for poly in rt.modelspace().query("POLYLINE"):
        owner_color = poly.dxf.get("color", 256)
        owner_layer = poly.dxf.get("layer", "0")
        for vertex in poly.vertices:
            assert vertex.dxf.get("color", 256) == owner_color
            assert vertex.dxf.get("layer", "0") == owner_layer

    # 6. REGION entities survive even when downgrading to AC1021 (SAB -> SAT).
    src_regions = len(list(src_doc.modelspace().query("REGION")))
    rt_regions = len(list(rt.modelspace().query("REGION")))
    assert rt_regions == src_regions

    # 7. Exact entity alignment: non-proxy source entities + expanded proxy graphics.
    src_non_proxy = sum(
        1 for entity in src_doc.modelspace() if entity.dxftype() != "ACAD_PROXY_ENTITY"
    )
    assert staged_count == src_non_proxy + expanded_count


# ---------------------------------------------------------------------------
# Tier-1 ("第一档") App Size Optimization & Font Preservation Guardrails
# ---------------------------------------------------------------------------


def test_tier1_slimming_config_and_frontend_font_preservation() -> None:
    # 1. Cargo.toml [profile.release]
    cargo = tomllib.loads((ROOT / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8"))
    release = cargo["profile"]["release"]
    assert release["lto"] is True
    assert release["codegen-units"] == 1
    assert release["opt-level"] == "s"
    assert release["strip"] is True
    assert release["panic"] == "abort"

    # 2. requirements.txt: plain uvicorn + explicit PyYAML (no uvicorn[standard])
    req_lines = [
        line.strip()
        for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert not any("uvicorn[standard]" in line for line in req_lines)
    assert any(line.startswith("uvicorn") for line in req_lines)
    assert any(line.lower().startswith("pyyaml") for line in req_lines)

    # 3. PyInstaller spec: dead hiddenimports removed, safe excludes, mpl-data filter,
    #    non-Windows strip, macOS PIL/.dylibs deduplication.
    spec_text = (
        ROOT / "packaging" / "pyinstaller" / "forming_grinder_cad.spec"
    ).read_text(encoding="utf-8")
    assert "ezdxf.addons.drawing" not in spec_text
    assert 'sys.platform != "win32"' in spec_text
    for excluded in (
        "setuptools",
        "pkg_resources",
        "pydoc",
        "pydoc_data",
        "doctest",
        "numpy.f2py",
        "numpy.testing",
        "mpl_toolkits",
        "uvloop",
        "watchfiles",
        "websockets",
        "httptools",
    ):
        assert f'"{excluded}"' in spec_text
    # unittest must NOT be excluded because pyparsing imports unittest at startup.
    assert '"unittest"' not in spec_text

    # Execute the spec helper functions in isolation to unit-test their logic.
    namespace: dict[str, object] = {"Path": Path, "sys": sys}
    helper_block = spec_text.split("matplotlib_datas = [", 1)[0]
    helper_block = "\n".join(
        line
        for line in helper_block.splitlines()
        if "PyInstaller" not in line and "SPECPATH" not in line
    )
    exec(helper_block, namespace)
    keep_mpl = namespace["_keep_matplotlib_data"]
    assert keep_mpl("matplotlib/mpl-data/matplotlibrc") is True
    assert keep_mpl("matplotlib/mpl-data/fonts/ttf/DejaVuSans.ttf") is True
    assert keep_mpl("matplotlib/mpl-data/fonts/ttf/DejaVuSans-Bold.ttf") is True
    assert keep_mpl("matplotlib/mpl-data/fonts/ttf/STIXGeneral.ttf") is True
    assert keep_mpl("matplotlib/mpl-data/fonts/ttf/LastResortHE-Regular.ttf") is True
    assert keep_mpl("matplotlib/mpl-data/fonts/ttf/LICENSE_DEJAVU") is True
    assert keep_mpl("matplotlib/mpl-data/fonts/ttf/LICENSE_STIX") is True
    assert keep_mpl("matplotlib/mpl-data/fonts/ttf/LICENSE_LASTRESORT") is True
    assert keep_mpl("matplotlib/mpl-data/fonts/ttf/DejaVuSerif.ttf") is False
    assert keep_mpl("matplotlib/mpl-data/fonts/ttf/cmr10.ttf") is False
    assert keep_mpl("matplotlib/mpl-data/sample_data/grace_hopper.jpg") is False
    assert keep_mpl("matplotlib/mpl-data/fonts/afm/phvr8a.afm") is False
    assert keep_mpl("matplotlib/mpl-data/fonts/pdfcorefonts/Helvetica.afm") is False
    assert keep_mpl("matplotlib/backends/web_backend/js/mpl.js") is False

    dedup = namespace["_deduplicate_macos_pil_dylibs"]
    orig_platform = sys.platform
    try:
        namespace["sys"] = type("FakeSys", (), {"platform": "darwin"})()
        bins, datas = dedup(
            [
                ("PIL/.dylibs/libtiff.6.dylib", "/venv/PIL/.dylibs/libtiff.6.dylib", "BINARY"),
                ("other.so", "/venv/other.so", "EXTENSION"),
            ],
            [
                ("libtiff.6.dylib", "PIL/.dylibs/libtiff.6.dylib", "SYMLINK"),
                ("templates/a.dxf", "/repo/templates/a.dxf", "DATA"),
            ],
        )
        assert ("libtiff.6.dylib", "/venv/PIL/.dylibs/libtiff.6.dylib", "BINARY") in bins
        assert not any(dest.startswith("PIL/.dylibs/") for dest, _, _ in bins)
        assert not any(kind == "SYMLINK" for _, _, kind in datas)
        assert ("templates/a.dxf", "/repo/templates/a.dxf", "DATA") in datas
    finally:
        namespace["sys"] = sys
        assert sys.platform == orig_platform

    # 4. User constraint guardrail: frontend Noto Sans SC fonts untouched!
    assert (ROOT / "frontend" / "src" / "noto-sans-sc.css").is_file()
    assert len(list((ROOT / "frontend" / "public" / "fonts" / "noto-sans-sc").glob("*.woff2"))) >= 50


def _resave_layout(task_id, offsets=()):
    status, _, raw = _call_asgi(
        "POST", f"/api/tasks/{task_id}/dimension-layout",
        body=json.dumps({"dimension_offsets": offsets}).encode(),
        headers={"content-type": "application/json"},
    )
    return status, json.loads(raw)


@pytest.mark.parametrize("mode", ["full", "compact"])
def test_layout_preserves_operator_files_on_save_and_reset(tmp_path, monkeypatch, mode):
    task_id, task_dir = _create_generated_task_with_dwg(tmp_path, monkeypatch)
    monkeypatch.setenv("CAD_STORAGE_MODE", mode)
    folder = next(task_dir.rglob("*.dwg")).parent
    copies = [folder / "手工修订副本.dwg", folder / "另存" / "手工图.dxf",
              folder / "另存" / "手工图_debug.dxf", folder / "记录.json", folder / "截图.png"]
    for path in copies:
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"manual copy")
    status, result = _resave_layout(task_id)
    assert status == 200, result.get("detail")
    key = next(p["dim_key"] for v in result["scene"]["views"] for p in v["primitives"]
               if p.get("role") == "slot_width")
    for offsets in ([{"dim_key": key, "dy": -1}], []):
        status, result = _resave_layout(task_id, offsets)
        assert status == 200, result.get("detail")
        assert all(path.read_bytes() == b"manual copy" for path in copies)


def test_layout_retires_only_previous_dwg_and_rolls_back_if_locked(tmp_path, monkeypatch):
    task_id, task_dir = _create_generated_task_with_dwg(tmp_path, monkeypatch)
    old_dwg = next(task_dir.rglob("*.dwg"))
    before = _snapshot_tree(task_dir)
    monkeypatch.setattr(web_api, "dwg_conversion_available", lambda: False)
    unlink = Path.unlink

    def locked(path, *args, **kwargs):
        if path.resolve() == old_dwg.resolve():
            raise PermissionError("AutoCAD lock")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "unlink", locked)
        status, body = _resave_layout(task_id)
        assert status == 409 and "DWG" in body["detail"]
        assert _snapshot_tree(task_dir) == before
    status, body = _resave_layout(task_id)
    assert status == 200 and "release_dxf" in body["files"]
    assert not old_dwg.exists() and "release_dwg" not in body["files"]
    old_dwg.write_bytes(b"restored outdated drawing")
    with pytest.raises(web_api.HTTPException) as exc:
        web_api._resolve_task_file(task_id, old_dwg.relative_to(task_dir).as_posix())
    assert exc.value.status_code == 404


def test_layout_checks_physical_geometry_on_pre_digest_tasks(tmp_path, monkeypatch):
    task_id, task_dir = _create_generated_task_with_dwg(tmp_path, monkeypatch)
    report_path = next(task_dir.rglob("*_report.json"))
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report.pop("release_geometry_sha256")
    report_path.write_text(json.dumps(report), encoding="utf-8")
    release = Path(report["paths"]["release_dxf"])
    original = release.read_bytes()
    doc = ezdxf.readfile(release)
    arc = next(iter(doc.modelspace().query('ARC[layer=="PARAM_SLOT"]')))
    arc.dxf.center = arc.dxf.center + (0, 0.005, 0)
    doc.saveas(release)
    before = _snapshot_tree(task_dir)
    status, body = _resave_layout(task_id)
    assert status == 409 and "另建任务" in body["detail"]
    assert _snapshot_tree(task_dir) == before
    # A legacy compacted task lacks both DXF and digest, so it cannot be re-certified.
    release.unlink()
    before = _snapshot_tree(task_dir)
    assert _resave_layout(task_id)[0] == 409
    assert _snapshot_tree(task_dir) == before
    release.write_bytes(original)
    assert _resave_layout(task_id)[0] == 200


def test_layout_rejects_unknown_dimension_without_saving(tmp_path, monkeypatch):
    task_id, task_dir = _create_generated_task_with_dwg(tmp_path, monkeypatch)
    before = _snapshot_tree(task_dir)
    status, body = _resave_layout(task_id, [{"dim_key": "obsolete:radial", "dx": 1}])
    assert status == 422 and "无法匹配" in body["detail"]
    assert _snapshot_tree(task_dir) == before
