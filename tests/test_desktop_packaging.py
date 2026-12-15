from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

from desktop.version import APP_VERSION


ROOT = Path(__file__).resolve().parents[1]


def _file_mode(path: Path) -> str:
    if not (ROOT / ".git").exists():
        return f"100{path.stat().st_mode & 0o777:03o}"
    completed = subprocess.run(
        ["git", "ls-files", "--stage", "--", path.relative_to(ROOT).as_posix()],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.split(maxsplit=1)[0]


def test_desktop_versions_are_consistent() -> None:
    completed = subprocess.run(
        [sys.executable, "scripts/check_versions.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)["version"] == APP_VERSION


def test_tauri_requires_signed_updater_artifacts_and_localhost_endpoint() -> None:
    config = json.loads((ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    assert config["bundle"]["createUpdaterArtifacts"] is True
    assert config["bundle"]["icon"] == [
        "icons/32x32.png",
        "icons/128x128.png",
        "icons/128x128@2x.png",
        "icons/icon.icns",
        "icons/icon.ico",
    ]
    assert config["plugins"]["updater"]["pubkey"]
    assert config["plugins"]["updater"]["endpoints"] == [
        "https://forming-grinder-guide-cad-1424134622.cos.ap-shanghai.myqcloud.com/updates/stable/latest.json",
        "https://github.com/1650296983-beep/Parametric-Forming-Grinder-Guide-CAD/releases/latest/download/latest.json"
    ]
    assert "forming-grinder-guide-cad-1424134622.cos.ap-shanghai.myqcloud.com" in (
        config["app"]["security"]["csp"]
    )
    hooks = ROOT / "packaging" / "windows" / "updater_hooks.nsh"
    assert config["bundle"]["windows"]["nsis"]["installerHooks"] == "../packaging/windows/updater_hooks.nsh"
    assert "NSIS_HOOK_PREINSTALL" in hooks.read_text(encoding="utf-8")
    assert "forming_grinder_cad_sidecar.exe" in hooks.read_text(encoding="utf-8")
    rust = (ROOT / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert 'format!("http://127.0.0.1:{port}")' in rust
    assert ".arg(\"0\")" in rust
    assert "engine.take_running()" in rust
    assert "stop_running_process(" in rust
    assert "fn prepare_for_update" in rust
    prepare_body = rust.split("fn prepare_for_update", 1)[1].split("\nfn ", 1)[0]
    assert "engine.take_running()" in prepare_body
    assert "stop_running_process(" in prepare_body
    exit_body = rust.split("RunEvent::Exit", 1)[1].split("RunEvent::WindowEvent", 1)[0]
    assert "engine.take_running()" in exit_body
    assert "stop_running_process(" in exit_body


def test_windows_release_hides_console_and_downloads_use_save_dialog() -> None:
    main = (ROOT / "src-tauri" / "src" / "main.rs").read_text(encoding="utf-8")
    rust = (ROOT / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    capability = json.loads(
        (ROOT / "src-tauri" / "capabilities" / "default.json").read_text(encoding="utf-8")
    )
    app = (ROOT / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")

    assert 'windows_subsystem = "windows"' in main
    assert "tauri_plugin_fs::init()" in rust
    assert "dialog:allow-save" in capability["permissions"]
    assert "fs:allow-write-file" in capability["permissions"]
    assert "await save(" in app
    assert "await writeFile(target, content)" in app
    assert "已保存到：" in app
    assert 'source.protocol !== "http:"' in app
    assert '"127.0.0.1"' in app


def test_windows_ui_uses_native_smooth_chinese_font_stack() -> None:
    styles = (ROOT / "frontend" / "src" / "styles.css").read_text(encoding="utf-8")

    assert '"Noto Sans SC Variable"' in styles
    assert '"Segoe UI Variable Text"' in styles
    assert '"Microsoft YaHei UI"' in styles
    assert '"Cascadia Mono"' in styles
    assert "font-weight: 800" not in styles
    assert (ROOT / "frontend" / "src" / "noto-sans-sc.css").exists()
    assert list((ROOT / "frontend" / "public" / "fonts" / "noto-sans-sc").glob("*.woff2"))


def test_release_workflow_is_tag_gated_and_checks_all_release_blockers() -> None:
    workflow = (ROOT / ".github" / "workflows" / "release-windows.yml").read_text(encoding="utf-8")
    assert 'tags:' in workflow and '"v*"' in workflow
    for required in (
        "python -m pytest",
        "scripts/run_regression_tests.py",
        "total_cases",
        "npm audit",
        "smoke_sidecar.py",
        "TAURI_SIGNING_PRIVATE_KEY",
        "Failed to add bundler type to the binary",
        "does not match the public key",
        "rsign verify",
        "patch_updater_signature_key_id.py",
        "generate_latest_json.py",
        "Forming-Grinder-CAD_${version}_x64-setup.exe",
        "SHA256SUMS.txt",
        '[IO.File]::WriteAllText(',
        '$checksumLines -join "`n"',
    ):
        assert required in workflow


def test_windows_validation_workflow_never_publishes_or_requires_signing_secrets() -> None:
    workflow = (
        ROOT / ".github" / "workflows" / "validate-windows-desktop.yml"
    ).read_text(encoding="utf-8")
    assert "workflow_dispatch:" in workflow
    assert "pull_request:" in workflow
    assert "actions/upload-artifact@v4" in workflow
    assert "createUpdaterArtifacts = $false" in workflow
    assert "Failed to add bundler type to the binary" in workflow
    assert "release_created=false" in workflow
    assert "softprops/action-gh-release" not in workflow
    assert "TAURI_SIGNING_PRIVATE_KEY" not in workflow
    assert "push:" not in workflow


def test_release_waits_for_parallel_verification_and_signed_build() -> None:
    import yaml

    workflow = yaml.safe_load((ROOT / ".github/workflows/release-windows.yml").read_text())
    jobs = workflow["jobs"]
    assert "needs" not in jobs["verify"]
    assert "needs" not in jobs["build"]
    assert set(jobs["publish"]["needs"]) == {"verify", "build"}
    for name in ("verify", "build"):
        assert not any("action-gh-release" in step.get("uses", "") for step in jobs[name]["steps"])
    publish_steps = jobs["publish"]["steps"]
    assert "sha256sum -c SHA256SUMS.txt" in publish_steps[-2]["run"]
    assert publish_steps[-1]["with"]["draft"] is True


def test_windows_workflows_use_parallel_ci_and_shared_caches() -> None:
    import yaml

    release_path = ROOT / ".github" / "workflows" / "release-windows.yml"
    validate_path = ROOT / ".github" / "workflows" / "validate-windows-desktop.yml"
    release_text = release_path.read_text(encoding="utf-8")
    validate_text = validate_path.read_text(encoding="utf-8")
    release_yaml = yaml.safe_load(release_text)
    validate_yaml = yaml.safe_load(validate_text)

    for text in (release_text, validate_text):
        assert "pytest-xdist" in text
        assert "python -m pytest -n auto --dist worksteal" in text
        assert 'shared-key: "tauri-windows-release"' in text
        assert "Add-MpPreference -ExclusionPath" in text

    build_steps = release_yaml["jobs"]["build"]["steps"]
    rust_cache_step = next(step for step in build_steps if step.get("uses") == "Swatinem/rust-cache@v2")
    assert rust_cache_step["with"]["shared-key"] == "tauri-windows-release"
    assert rust_cache_step["with"]["workspaces"] == "src-tauri -> target"
    rsign_cache_step = next(step for step in build_steps if step.get("id") == "cache-rsign2")
    assert rsign_cache_step["uses"] == "actions/cache@v4"
    assert "rsign2" in rsign_cache_step["with"]["key"]

    validate_steps = validate_yaml["jobs"]["validate"]["steps"]
    validate_rust_cache = next(step for step in validate_steps if step.get("uses") == "Swatinem/rust-cache@v2")
    assert validate_rust_cache["with"]["shared-key"] == "tauri-windows-release"
    assert validate_rust_cache["with"]["workspaces"] == "src-tauri -> target"

    # Keep pytest-xdist out of runtime requirements.txt so sidecar size stays lean.
    req_text = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "pytest-xdist" not in req_text


def test_cos_workflow_is_recovery_only_and_local_publisher_is_primary() -> None:
    workflow = (
        ROOT / ".github" / "workflows" / "publish-cos-mirror.yml"
    ).read_text(encoding="utf-8")
    for required in (
        "workflow_dispatch:",
        "Checkout current audited publisher",
        "ref: main",
        "TENCENT_COS_BUCKET",
        "TENCENT_COS_REGION",
        "TENCENT_COS_SECRET_ID",
        "TENCENT_COS_SECRET_KEY",
        "requirements-cos-publish.txt",
        "publish_github_release_to_cos.py",
        '--tag "$RELEASE_TAG"',
        '--repository "$GITHUB_REPOSITORY"',
        "updates/stable/latest.json",
    ):
        assert required in workflow
    assert "release:" not in workflow
    assert "DeleteObject" not in workflow

    local_wrapper = ROOT / "scripts" / "publish_cos_release_local.sh"
    local_publisher = ROOT / "scripts" / "publish_github_release_to_cos.py"
    keychain_setup = ROOT / "scripts" / "configure_cos_publisher_keychain.sh"
    assert _file_mode(local_wrapper) == "100755"
    assert _file_mode(keychain_setup) == "100755"
    for required in (
        "prepare_release_assets",
        "SHA256SUMS.txt",
        "publish_release",
        "load_publisher_credentials",
    ):
        assert required in local_publisher.read_text(encoding="utf-8")


def test_update_ui_covers_expected_user_visible_states() -> None:
    app = (ROOT / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    for message in (
        "当前已是最新版本",
        "无法访问更新服务；离线 CAD 功能不受影响",
        "更新包签名验证失败，已拒绝安装；当前版本已保留",
        "更新安装完成，正在重新启动应用",
        'invoke("prepare_for_update")',
        "availableUpdate.download(",
        "availableUpdate.install()",
        "relaunch",
    ):
        assert message in app


def test_updater_bridge_signature_changes_only_key_id() -> None:
    import base64

    from scripts.patch_updater_signature_key_id import patch_signature

    source_id = "F3263CB3188BF75C"
    target_id = "F3263C63188BF75C"
    primary = b"ED" + int(source_id, 16).to_bytes(8, "little") + bytes(range(64))
    decoded = "\n".join(
        [
            "untrusted comment: test",
            base64.b64encode(primary).decode("ascii"),
            "trusted comment: test",
            base64.b64encode(bytes(range(64))).decode("ascii"),
        ]
    ) + "\n"
    outer = base64.b64encode(decoded.encode("utf-8")).decode("ascii")

    patched_outer = patch_signature(outer, source_id, target_id)
    patched_lines = base64.b64decode(patched_outer).decode("utf-8").splitlines()
    patched_primary = base64.b64decode(patched_lines[1])

    assert patched_primary[:2] == b"ED"
    assert patched_primary[2:10] == int(target_id, 16).to_bytes(8, "little")
    assert patched_primary[10:] == primary[10:]
    assert patched_lines[2:] == decoded.splitlines()[2:]


def test_latest_json_requires_a_signed_installer(tmp_path: Path) -> None:
    installer = tmp_path / "Forming-Grinder-CAD_1.0.0_x64-setup.exe"
    installer.write_bytes(b"installer")
    output = tmp_path / "latest.json"
    command = [
        sys.executable,
        "scripts/generate_latest_json.py",
        "--version",
        "1.0.0",
        "--repository",
        "owner/repository",
        "--installer",
        str(installer),
        "--output",
        str(output),
    ]

    unsigned = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)

    assert unsigned.returncode != 0
    assert "unsigned updates are forbidden" in unsigned.stderr
    assert not output.exists()

    Path(f"{installer}.sig").write_text("trusted-updater-signature", encoding="utf-8")
    signed = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
    manifest = json.loads(output.read_text(encoding="utf-8"))

    assert signed.returncode == 0, signed.stderr
    assert manifest["platforms"]["windows-x86_64"]["signature"] == "trusted-updater-signature"
    assert manifest["platforms"]["windows-x86_64"]["url"].endswith(installer.name)

    cos_output = tmp_path / "latest-cos.json"
    cos_command = [
        sys.executable,
        "scripts/generate_latest_json.py",
        "--version",
        "1.0.0",
        "--download-base-url",
        "https://example-1250000000.cos.ap-shanghai.myqcloud.com/updates/releases/v1.0.0",
        "--installer",
        str(installer),
        "--output",
        str(cos_output),
    ]
    cos_result = subprocess.run(
        cos_command,
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    cos_manifest = json.loads(cos_output.read_text(encoding="utf-8"))

    assert cos_result.returncode == 0, cos_result.stderr
    assert cos_manifest["platforms"]["windows-x86_64"]["url"] == (
        "https://example-1250000000.cos.ap-shanghai.myqcloud.com/"
        f"updates/releases/v1.0.0/{installer.name}"
    )


def test_pyinstaller_spec_preserves_matplotlib_last_resort_fallback_font() -> None:
    spec_text = (
        ROOT / "packaging" / "pyinstaller" / "forming_grinder_cad.spec"
    ).read_text(encoding="utf-8")
    namespace: dict[str, object] = {"Path": Path, "sys": sys}
    helper_block = spec_text.split("matplotlib_datas = [", 1)[0]
    helper_block = "\n".join(
        line
        for line in helper_block.splitlines()
        if "PyInstaller" not in line and "SPECPATH" not in line
    )
    exec(helper_block, namespace)
    keep_mpl = namespace["_keep_matplotlib_data"]
    assert keep_mpl("matplotlib/mpl-data/fonts/ttf/LastResortHE-Regular.ttf") is True
    assert keep_mpl("matplotlib/mpl-data/fonts/ttf/LICENSE_LASTRESORT") is True
    assert keep_mpl("matplotlib/mpl-data/fonts/ttf/DejaVuSans.ttf") is True
    assert keep_mpl("matplotlib/mpl-data/fonts/ttf/STIXGeneral.ttf") is True
    assert keep_mpl("matplotlib/mpl-data/fonts/ttf/LICENSE_DEJAVU") is True
    assert keep_mpl("matplotlib/mpl-data/fonts/ttf/LICENSE_STIX") is True


def test_windows_upgrade_cleans_stale_sidecar_and_pins_uvicorn_protocols() -> None:
    hooks_text = (ROOT / "packaging" / "windows" / "updater_hooks.nsh").read_text(encoding="utf-8")
    kill_index = hooks_text.index("nsExec::ExecToStack")
    end_label = "${_FGCAD_SIDECAR_CLEANUP_DONE}"
    for guard in (
        'StrCmp $INSTDIR ""',
        r'IfFileExists "$INSTDIR\sidecar\forming_grinder_cad_sidecar.exe" 0',
        r'IfFileExists "$INSTDIR\sidecar\_internal\templates\triple_single_down_up\config.yaml" 0',
    ):
        assert hooks_text.index(f"{guard} {end_label}") < kill_index
    removals = [line.strip() for line in hooks_text.splitlines() if line.strip().startswith("RMDir")]
    assert removals == [r'RMDir /r "$INSTDIR\sidecar\_internal"'] * 2
    assert kill_index < hooks_text.index(removals[0])
    assert hooks_text.rindex(removals[-1]) < hooks_text.index(f"{end_label}:")

    sidecar_text = (ROOT / "desktop" / "sidecar_entry.py").read_text(encoding="utf-8")
    for setting in ('loop="asyncio"', 'http="h11"', 'ws="none"', 'lifespan="on"'):
        assert setting in sidecar_text

    spec_text = (
        ROOT / "packaging" / "pyinstaller" / "forming_grinder_cad.spec"
    ).read_text(encoding="utf-8")
    hidden_block = spec_text.split("hiddenimports = ", 1)[1].split("excludes = ", 1)[0]
    excludes_block = spec_text.split("excludes = ", 1)[1].split("icon_path = ", 1)[0]
    for banned_hidden in (
        "uvicorn.loops.auto",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets.auto",
    ):
        assert f'"{banned_hidden}"' not in hidden_block
    for required_exclude in (
        "websockets",
        "httptools",
        "wsproto",
        "uvicorn.loops.auto",
        "uvicorn.loops.uvloop",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.http.httptools_impl",
        "uvicorn.protocols.websockets",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.protocols.websockets.websockets_impl",
        "uvicorn.protocols.websockets.websockets_sansio_impl",
        "uvicorn.protocols.websockets.wsproto_impl",
    ):
        assert f'"{required_exclude}"' in excludes_block

    app_text = (ROOT / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert "引擎未连接（暂无法检测）" in app_text
