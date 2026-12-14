from __future__ import annotations

import json
from pathlib import Path

import pytest

from desktop import runtime_paths
from src.web_api import _task_retention_days


@pytest.mark.parametrize("has_stderr", (True, False))
@pytest.mark.parametrize("error_kind", ("release", "relief"))
def test_frozen_generator_exits_normally_for_expected_rejections(monkeypatch, capsys, has_stderr, error_kind):
    import sys
    from desktop import sidecar_entry
    from src import generate_machine
    from src.block_geometry import BlockReliefGeometryError

    def rejected_generation():
        error_type = generate_machine.ReleaseValidationError if error_kind == "release" else BlockReliefGeometryError
        raise error_type("尺寸 12.00 定义点未绑定几何")

    monkeypatch.setattr(sys, "argv", ["sidecar", "generate-machine", "--machine-id", "double_head_up_down"])
    monkeypatch.setattr(generate_machine, "main", rejected_generation)
    if not has_stderr:
        monkeypatch.setattr(sys, "stderr", None)

    assert sidecar_entry.main() == 1
    if has_stderr:
        assert "尺寸 12.00" in capsys.readouterr().err


def test_frozen_generator_logs_and_returns_error_code_for_unexpected_errors(
    monkeypatch,
    capsys,
    tmp_path,
):
    import sys
    from desktop import sidecar_entry
    from src import generate_machine

    def broken_generation():
        raise RuntimeError("unexpected engine error")

    monkeypatch.setattr(sys, "argv", ["sidecar", "generate-machine"])
    monkeypatch.setattr(generate_machine, "main", broken_generation)
    monkeypatch.setenv("CAD_DESKTOP_MODE", "1")
    monkeypatch.setenv("CAD_APP_DATA_ROOT", str(tmp_path))

    assert sidecar_entry.main() == 1
    captured_err = capsys.readouterr().err
    assert "RuntimeError" in captured_err
    assert "unexpected engine error" in captured_err
    error_log = tmp_path / "logs" / "generator_error.log"
    assert "RuntimeError: unexpected engine error" in error_log.read_text(encoding="utf-8")


def test_bounded_log_rotates_once_threshold_is_exceeded(tmp_path: Path) -> None:
    log_path = tmp_path / "logs" / "generator_error.log"
    runtime_paths.append_bounded_log(log_path, "first entry\n", max_bytes=20)
    runtime_paths.append_bounded_log(log_path, "second entry exceeding limit\n", max_bytes=20)
    runtime_paths.append_bounded_log(log_path, "third entry after rotation\n", max_bytes=20)

    rotated = tmp_path / "logs" / "generator_error.log.1"
    assert rotated.is_file()
    assert "third entry after rotation" in log_path.read_text(encoding="utf-8")


def test_atomic_write_retries_permission_error_and_cleans_temp_on_failure(
    tmp_path: Path,
    monkeypatch,
) -> None:
    target = tmp_path / "settings.json"
    real_replace = runtime_paths.os.replace
    attempts = {"count": 0}

    def flaky_replace(src, dst):
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise PermissionError("file locked by reader")
        return real_replace(src, dst)

    monkeypatch.setattr(runtime_paths.os, "replace", flaky_replace)
    monkeypatch.setattr(runtime_paths.time, "sleep", lambda _delay: None)
    runtime_paths.atomic_write_text(target, '{"ok": true}')

    assert attempts["count"] == 3
    assert json.loads(target.read_text(encoding="utf-8")) == {"ok": True}
    assert not list(tmp_path.glob("*.tmp"))

    def always_locked(_src, _dst):
        raise PermissionError("permanently locked")

    monkeypatch.setattr(runtime_paths.os, "replace", always_locked)
    with pytest.raises(PermissionError):
        runtime_paths.atomic_write_text(target, '{"ok": false}', max_attempts=2)
    assert not list(tmp_path.glob("*.tmp"))


def test_sidecar_serve_cleans_up_socket_status_file_and_temp_on_failure(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from desktop import sidecar_entry
    import uvicorn

    monkeypatch.setenv("CAD_DESKTOP_MODE", "1")
    monkeypatch.setenv("CAD_APP_DATA_ROOT", str(tmp_path))
    runtime = runtime_paths.get_runtime_paths(migrate=False)
    stale_temp = runtime.temp / "stale.tmp"
    stale_temp.write_text("disposable", encoding="utf-8")
    status_file = tmp_path / "status.json"
    observed: dict[str, object] = {}

    class ExplodingServer:
        def __init__(self, _config):
            self.should_exit = False

        def run(self, sockets=None):
            observed["sockets"] = sockets
            observed["status_exists_during_run"] = status_file.is_file()
            raise RuntimeError("boom")

    monkeypatch.setattr(uvicorn, "Server", ExplodingServer)
    with pytest.raises(RuntimeError, match="boom"):
        sidecar_entry._serve(0, status_file)

    assert not stale_temp.exists()
    assert not status_file.exists()
    sockets = observed["sockets"]
    assert observed["status_exists_during_run"] is True
    assert sockets and sockets[0].fileno() == -1


def test_sidecar_uvicorn_config_ignores_stale_namespace_packages(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import sys
    from desktop import sidecar_entry
    import uvicorn

    stale_internal = tmp_path / "stale_internal"
    for package_name in ("websockets", "httptools", "watchfiles", "uvloop", "wsproto"):
        (stale_internal / package_name).mkdir(parents=True)
        for loaded_name in list(sys.modules):
            if loaded_name == package_name or loaded_name.startswith(f"{package_name}."):
                monkeypatch.delitem(sys.modules, loaded_name, raising=False)

    monkeypatch.syspath_prepend(str(stale_internal))
    monkeypatch.setenv("CAD_DESKTOP_MODE", "1")
    monkeypatch.setenv("CAD_APP_DATA_ROOT", str(tmp_path / "data"))
    status_file = tmp_path / "status.json"
    observed: dict[str, object] = {}

    class InspectingServer:
        def __init__(self, config):
            config.load()
            observed["config"] = config
            self.should_exit = False

        def run(self, sockets=None):
            observed["sockets"] = sockets

    monkeypatch.setattr(uvicorn, "Server", InspectingServer)
    assert sidecar_entry._serve(0, status_file) == 0

    config = observed["config"]
    assert config.loop == "asyncio"
    assert config.http == "h11"
    assert config.ws == "none"
    assert config.lifespan == "on"
    assert config.http_protocol_class.__name__ == "H11Protocol"
    assert config.ws_protocol_class is None


def test_frozen_generator_captures_chinese_paths_on_english_windows(monkeypatch):
    import io
    import sys
    from desktop import sidecar_entry
    from src import generate_machine

    output = io.BytesIO()
    errors = io.BytesIO()
    stdout = io.TextIOWrapper(output, encoding="cp1252", write_through=True)
    stderr = io.TextIOWrapper(errors, encoding="cp1252", write_through=True)

    def completed_generation():
        print("RELEASE_DXF: C:/任务/双头机（上下）.dxf")
        print("校验报告已生成", file=sys.stderr)
        return 0

    monkeypatch.setattr(sys, "argv", ["sidecar", "generate-machine"])
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)
    monkeypatch.setattr(generate_machine, "main", completed_generation)

    assert sidecar_entry.main() == 0
    assert "任务/双头机（上下）.dxf" in output.getvalue().decode("utf-8")
    assert "校验报告已生成" in errors.getvalue().decode("utf-8")


def test_desktop_paths_use_configured_unicode_data_root(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "用户数据" / "FormingGrinderCAD"
    monkeypatch.setenv("CAD_DESKTOP_MODE", "1")
    monkeypatch.setenv("CAD_APP_DATA_ROOT", str(root))

    paths = runtime_paths.get_runtime_paths(migrate=False)

    assert paths.tasks == root / "tasks"
    assert paths.output == root / "output"
    assert paths.temp == root / "temp"
    assert paths.logs == root / "logs"
    assert all(path.is_dir() for path in (paths.tasks, paths.output, paths.temp, paths.logs))


def test_legacy_migration_copies_without_deleting_or_overwriting(tmp_path: Path, monkeypatch) -> None:
    resources = tmp_path / "resources"
    legacy = resources / "output" / "web_tasks" / "abc123def456"
    legacy.mkdir(parents=True)
    (legacy / "input.json").write_text("{}", encoding="utf-8")
    data_root = tmp_path / "data"
    monkeypatch.setenv("CAD_DESKTOP_MODE", "1")
    monkeypatch.setenv("CAD_RESOURCE_ROOT", str(resources))
    monkeypatch.setenv("CAD_APP_DATA_ROOT", str(data_root))

    paths = runtime_paths.get_runtime_paths()

    assert (paths.tasks / "abc123def456" / "input.json").is_file()
    assert (legacy / "input.json").is_file()
    marker = json.loads((data_root / ".legacy_tasks_migrated.json").read_text(encoding="utf-8"))
    assert marker["copied_tasks"] == 1
    assert runtime_paths.migrate_legacy_tasks(paths) == 0


def test_legacy_migration_rebases_report_paths_into_migrated_task_dir(
    tmp_path: Path,
    monkeypatch,
) -> None:
    resources = tmp_path / "resources"
    legacy = resources / "output" / "web_tasks" / "abc123def456"
    dxf_dir = legacy / "artifacts" / "dxf"
    preview_dir = legacy / "artifacts" / "preview"
    report_dir = legacy / "artifacts" / "reports"
    dxf_dir.mkdir(parents=True)
    preview_dir.mkdir(parents=True)
    report_dir.mkdir(parents=True)
    old_release = dxf_dir / "guide.dxf"
    old_preview = preview_dir / "guide.png"
    old_release.write_bytes(b"release")
    old_preview.write_bytes(b"preview")
    (legacy / "input.json").write_text("{}", encoding="utf-8")
    (report_dir / "guide_report.json").write_text(
        json.dumps(
            {
                "release_allowed": True,
                "paths": {
                    "release_dxf": str(old_release),
                    "preview_png": str(old_preview),
                },
                "inspection": {"release_allowed": True, "dxf_path": str(old_release)},
            }
        ),
        encoding="utf-8",
    )

    data_root = tmp_path / "data"
    monkeypatch.setenv("CAD_DESKTOP_MODE", "1")
    monkeypatch.setenv("CAD_RESOURCE_ROOT", str(resources))
    monkeypatch.setenv("CAD_APP_DATA_ROOT", str(data_root))

    paths = runtime_paths.get_runtime_paths()
    migrated_report = json.loads(
        (paths.tasks / "abc123def456" / "artifacts" / "reports" / "guide_report.json").read_text(
            encoding="utf-8"
        )
    )
    expected_release = (paths.tasks / "abc123def456" / "artifacts" / "dxf" / "guide.dxf").resolve()
    expected_preview = (paths.tasks / "abc123def456" / "artifacts" / "preview" / "guide.png").resolve()
    assert Path(migrated_report["paths"]["release_dxf"]) == expected_release
    assert Path(migrated_report["paths"]["preview_png"]) == expected_preview
    assert Path(migrated_report["inspection"]["dxf_path"]) == expected_release


def test_temp_cleanup_never_deletes_tasks_or_formal_output(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CAD_DESKTOP_MODE", "1")
    monkeypatch.setenv("CAD_APP_DATA_ROOT", str(tmp_path))
    paths = runtime_paths.get_runtime_paths(migrate=False)
    (paths.temp / "scratch.txt").write_text("temp", encoding="utf-8")
    (paths.tasks / "release.dxf").write_text("formal", encoding="utf-8")
    (paths.output / "report.json").write_text("{}", encoding="utf-8")

    runtime_paths.clear_runtime_temp(paths)

    assert not (paths.temp / "scratch.txt").exists()
    assert (paths.tasks / "release.dxf").is_file()
    assert (paths.output / "report.json").is_file()


def test_desktop_tasks_default_to_long_term_retention(monkeypatch) -> None:
    monkeypatch.setenv("CAD_DESKTOP_MODE", "1")
    monkeypatch.delenv("CAD_TASK_RETENTION_DAYS", raising=False)

    assert _task_retention_days() == 0


def test_application_resource_upgrade_preserves_local_data(tmp_path: Path, monkeypatch) -> None:
    data_root = tmp_path / "用户数据" / "FormingGrinderCAD"
    monkeypatch.setenv("CAD_DESKTOP_MODE", "1")
    monkeypatch.setenv("CAD_APP_DATA_ROOT", str(data_root))
    monkeypatch.setenv("CAD_RESOURCE_ROOT", str(tmp_path / "installed-v1"))
    first = runtime_paths.get_runtime_paths(migrate=False)
    (first.tasks / "existing-task.json").write_text('{"version": 1}', encoding="utf-8")
    runtime_paths.write_settings({"autocad_core_console": "C:/AutoCAD/AcCoreConsole.exe"}, first)

    # An installer/update replaces immutable resources, not the LocalAppData root.
    monkeypatch.setenv("CAD_RESOURCE_ROOT", str(tmp_path / "installed-v2"))
    upgraded = runtime_paths.get_runtime_paths(migrate=False)

    assert upgraded.app_data_root == first.app_data_root
    assert (upgraded.tasks / "existing-task.json").read_text(encoding="utf-8") == '{"version": 1}'
    assert runtime_paths.read_settings(upgraded)["autocad_core_console"].endswith("AcCoreConsole.exe")
