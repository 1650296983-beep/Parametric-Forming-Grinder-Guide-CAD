from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
from urllib.parse import unquote

import pytest

from scripts import publish_github_release_to_cos as local_publisher
from scripts.publish_release_to_cos import (
    RemoteObject,
    STABLE_MANIFEST_KEY,
    build_release_plan,
    publish_release,
)


BUCKET = "forming-grinder-guide-cad-1424134622"
REGION = "ap-shanghai"
TAG = "v1.0.3"
ORIGIN = f"https://{BUCKET}.cos.{REGION}.myqcloud.com"


def _release_files(tmp_path: Path, version: str = "1.0.3") -> tuple[Path, Path]:
    installer = tmp_path / f"Forming-Grinder-CAD_{version}_x64-setup.exe"
    installer.write_bytes(b"signed-installer")
    signature = Path(f"{installer}.sig")
    signature.write_text("trusted-signature", encoding="utf-8")
    manifest = tmp_path / "latest-cos.json"
    manifest.write_text(
        json.dumps(
            {
                "version": version,
                "notes": "release",
                "pub_date": "2026-07-17T00:00:00Z",
                "platforms": {
                    "windows-x86_64": {
                        "signature": "trusted-signature",
                        "url": (
                            f"{ORIGIN}/updates/releases/v{version}/"
                            f"{installer.name}"
                        ),
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return installer, manifest


class _FakeCos:
    def __init__(self, remote: dict[str, bytes]) -> None:
        self.remote = remote
        self.uploaded_keys: list[str] = []

    def put_object(self, **kwargs: object) -> dict[str, str]:
        body = kwargs["Body"]
        assert hasattr(body, "read")
        key = str(kwargs["Key"])
        self.remote[key] = body.read()
        self.uploaded_keys.append(key)
        return {"ETag": "fake"}


def _inspector(remote: dict[str, bytes]):
    def inspect(url: str, *, capture_content: bool = False) -> RemoteObject | None:
        key = unquote(url.split(".myqcloud.com/", 1)[1])
        content = remote.get(key)
        if content is None:
            return None
        return RemoteObject(
            sha256=hashlib.sha256(content).hexdigest(),
            size=len(content),
            content=content if capture_content else None,
        )

    return inspect


def test_release_plan_uses_only_the_configured_updates_prefix(tmp_path: Path) -> None:
    installer, manifest = _release_files(tmp_path)

    plan = build_release_plan(
        bucket=BUCKET,
        region=REGION,
        tag=TAG,
        installer=installer,
        manifest=manifest,
    )

    assert [item.key for item in plan.immutable_objects] == [
        f"updates/releases/{TAG}/{installer.name}",
        f"updates/releases/{TAG}/{installer.name}.sig",
        f"updates/releases/{TAG}/latest.json",
    ]
    assert plan.stable_manifest.key == STABLE_MANIFEST_KEY


def test_release_publisher_promotes_stable_last_and_is_idempotent(tmp_path: Path) -> None:
    installer, manifest = _release_files(tmp_path)
    plan = build_release_plan(
        bucket=BUCKET,
        region=REGION,
        tag=TAG,
        installer=installer,
        manifest=manifest,
    )
    remote: dict[str, bytes] = {}
    client = _FakeCos(remote)
    inspect = _inspector(remote)

    publish_release(client, plan, inspect=inspect)

    assert client.uploaded_keys == [
        f"updates/releases/{TAG}/{installer.name}",
        f"updates/releases/{TAG}/{installer.name}.sig",
        f"updates/releases/{TAG}/latest.json",
        STABLE_MANIFEST_KEY,
    ]
    first_upload_count = len(client.uploaded_keys)

    publish_release(client, plan, inspect=inspect)

    assert len(client.uploaded_keys) == first_upload_count


def test_release_publisher_refuses_to_replace_versioned_content(tmp_path: Path) -> None:
    installer, manifest = _release_files(tmp_path)
    plan = build_release_plan(
        bucket=BUCKET,
        region=REGION,
        tag=TAG,
        installer=installer,
        manifest=manifest,
    )
    installer_key = f"updates/releases/{TAG}/{installer.name}"
    remote = {installer_key: b"different-existing-content"}
    client = _FakeCos(remote)

    with pytest.raises(RuntimeError, match="Refusing to overwrite"):
        publish_release(client, plan, inspect=_inspector(remote))

    assert client.uploaded_keys == []


def test_release_publisher_refuses_a_stable_downgrade(tmp_path: Path) -> None:
    installer, manifest = _release_files(tmp_path)
    plan = build_release_plan(
        bucket=BUCKET,
        region=REGION,
        tag=TAG,
        installer=installer,
        manifest=manifest,
    )
    remote = {
        STABLE_MANIFEST_KEY: json.dumps(
            {
                "version": "9.0.0",
                "platforms": {
                    "windows-x86_64": {
                        "signature": "future-signature",
                        "url": f"{ORIGIN}/updates/releases/v9.0.0/future.exe",
                    }
                },
            }
        ).encode("utf-8")
    }
    client = _FakeCos(remote)

    with pytest.raises(RuntimeError, match="Refusing to downgrade"):
        publish_release(client, plan, inspect=_inspector(remote))

    assert client.uploaded_keys == []


def test_local_publisher_prepares_a_deterministic_cos_manifest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    published_at = "2026-07-17T12:47:48Z"

    monkeypatch.setattr(
        local_publisher,
        "_release_metadata",
        lambda repository, requested_tag: {
            "tagName": TAG,
            "publishedAt": published_at,
            "url": "https://github.com/example/release",
        },
    )

    def fake_run(
        command: list[str],
        *,
        capture_output: bool = False,
        timeout_seconds: int | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del capture_output, timeout_seconds
        download_dir = Path(command[command.index("--dir") + 1])
        installer = download_dir / "Forming-Grinder-CAD_1.0.3_x64-setup.exe"
        installer.write_bytes(b"signed-installer")
        signature = Path(f"{installer}.sig")
        signature.write_text("trusted-signature", encoding="utf-8")
        github_manifest = download_dir / "latest.json"
        github_manifest.write_text(
            json.dumps(
                {
                    "version": "1.0.3",
                    "platforms": {
                        "windows-x86_64": {
                            "signature": "trusted-signature",
                            "url": (
                                "https://github.com/example/releases/download/"
                                f"{TAG}/{installer.name}"
                            ),
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        checksum_lines = [
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}"
            for path in (installer, signature, github_manifest)
        ]
        (download_dir / "SHA256SUMS.txt").write_text(
            "\n".join(checksum_lines) + "\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(local_publisher, "_run", fake_run)

    assets = local_publisher.prepare_release_assets(
        repository=local_publisher.DEFAULT_REPOSITORY,
        bucket=BUCKET,
        region=REGION,
        requested_tag=TAG,
        work_dir=tmp_path,
    )
    manifest = json.loads(assets.manifest.read_text(encoding="utf-8"))

    assert assets.tag == TAG
    assert manifest["pub_date"] == published_at
    assert manifest["version"] == "1.0.3"
    assert manifest["platforms"]["windows-x86_64"]["signature"] == (
        "trusted-signature"
    )
    assert manifest["platforms"]["windows-x86_64"]["url"] == (
        f"{ORIGIN}/updates/releases/{TAG}/{assets.installer.name}"
    )


def test_release_asset_download_retries_in_fresh_directories(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[Path, int | None]] = []

    def fake_run(
        command: list[str],
        *,
        capture_output: bool = False,
        timeout_seconds: int | None = None,
    ) -> subprocess.CompletedProcess[str]:
        del capture_output
        download_dir = Path(command[command.index("--dir") + 1])
        calls.append((download_dir, timeout_seconds))
        if len(calls) < 3:
            raise RuntimeError("unexpected EOF")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(local_publisher, "_run", fake_run)

    download_dir = local_publisher._download_release_assets(
        repository=local_publisher.DEFAULT_REPOSITORY,
        tag=TAG,
        work_dir=tmp_path,
        attempts=3,
        timeout_seconds=45,
    )

    assert download_dir == tmp_path / "github-release-attempt-3"
    assert calls == [
        (tmp_path / "github-release-attempt-1", 45),
        (tmp_path / "github-release-attempt-2", 45),
        (tmp_path / "github-release-attempt-3", 45),
    ]


@pytest.mark.parametrize("missing_index", [0, 1, 2])
def test_local_publisher_requires_all_three_release_checksums(
    tmp_path: Path, missing_index: int,
) -> None:
    installer, manifest = _release_files(tmp_path)
    paths = (installer, Path(f"{installer}.sig"), manifest.rename(tmp_path / "latest.json"))
    present = [path for index, path in enumerate(paths) if index != missing_index]
    (tmp_path / "SHA256SUMS.txt").write_text(
        "".join(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n" for path in present),
        encoding="utf-8",
    )

    with pytest.raises(RuntimeError, match="missing entries") as error:
        local_publisher._verify_downloaded_assets(tmp_path, installer_name=installer.name)
    assert paths[missing_index].name in str(error.value)


def test_local_publisher_prefers_environment_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        local_publisher,
        "_keychain_secret",
        lambda service: pytest.fail(f"unexpected Keychain lookup: {service}"),
    )

    credentials = local_publisher.load_publisher_credentials(
        {
            "TENCENT_COS_SECRET_ID": "secret-id",
            "TENCENT_COS_SECRET_KEY": "secret-key",
        }
    )

    assert credentials == ("secret-id", "secret-key")


def test_github_command_env_inherits_system_proxy_only_when_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        local_publisher,
        "getproxies",
        lambda: {"http": "http://127.0.0.1:1082", "https": "http://127.0.0.1:1082"},
    )

    inherited = local_publisher._github_command_env({"PATH": "/usr/bin"})
    assert inherited["HTTP_PROXY"] == "http://127.0.0.1:1082"
    assert inherited["HTTPS_PROXY"] == "http://127.0.0.1:1082"

    preserved = local_publisher._github_command_env(
        {"PATH": "/usr/bin", "HTTPS_PROXY": "http://127.0.0.1:9999"}
    )
    assert preserved["HTTPS_PROXY"] == "http://127.0.0.1:9999"
    assert "HTTP_PROXY" not in preserved


@pytest.mark.parametrize(
    "cache_state, expected_error",
    [
        ("valid", None),
        ("truncated", "Checksum mismatch"),
        ("rehashed", "does not match GitHub Release"),
    ],
)
def test_local_publisher_defaults_to_long_timeout_and_reuses_verified_assets_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cache_state: str,
    expected_error: str | None,
) -> None:
    assert local_publisher.DEFAULT_DOWNLOAD_TIMEOUT_SECONDS >= 600
    published_at = "2026-07-17T12:47:48Z"
    assets_dir = tmp_path / "cached"
    assets_dir.mkdir()
    installer = assets_dir / "Forming-Grinder-CAD_1.0.3_x64-setup.exe"
    installer.write_bytes(b"signed-installer")
    signature = Path(f"{installer}.sig")
    signature.write_text("trusted-signature", encoding="utf-8")
    github_manifest = assets_dir / "latest.json"
    github_manifest.write_text(
        json.dumps(
            {
                "version": "1.0.3",
                "platforms": {
                    "windows-x86_64": {
                        "signature": "trusted-signature",
                        "url": f"https://github.com/example/releases/download/{TAG}/{installer.name}",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    checksum_lines = [
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}"
        for path in (installer, signature, github_manifest)
    ]
    official_checksums = "\n".join(checksum_lines) + "\n"
    if cache_state != "valid":
        installer.write_bytes(b"partial")
    if cache_state == "rehashed":
        checksum_lines[0] = f"{hashlib.sha256(installer.read_bytes()).hexdigest()}  {installer.name}"
    (assets_dir / "SHA256SUMS.txt").write_text("\n".join(checksum_lines) + "\n", encoding="utf-8")

    monkeypatch.setattr(
        local_publisher,
        "_release_metadata",
        lambda repository, requested_tag: {
            "tagName": TAG,
            "publishedAt": published_at,
            "url": "https://github.com/example/release",
        },
    )
    def fake_download(command: list[str], *, timeout_seconds: int) -> subprocess.CompletedProcess[str]:
        assert command[:4] == ["gh", "release", "download", TAG]
        assert command[command.index("--repo") + 1] == local_publisher.DEFAULT_REPOSITORY
        assert command[command.index("--pattern"):] == ["--pattern", "SHA256SUMS.txt"]
        assert timeout_seconds == local_publisher.DEFAULT_DOWNLOAD_TIMEOUT_SECONDS
        download_dir = Path(command[command.index("--dir") + 1])
        (download_dir / "SHA256SUMS.txt").write_text(official_checksums, encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(local_publisher, "_run", fake_download)
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    def prepare() -> local_publisher.ReleaseAssets:
        return local_publisher.prepare_release_assets(
            repository=local_publisher.DEFAULT_REPOSITORY,
            bucket=BUCKET,
            region=REGION,
            requested_tag=TAG,
            work_dir=work_dir,
            assets_dir=assets_dir,
        )

    if expected_error:
        with pytest.raises(RuntimeError, match=expected_error):
            prepare()
        assert not (work_dir / "latest-cos.json").exists()
        return
    assets = prepare()
    assert assets.installer.is_relative_to(work_dir)
    installer.write_bytes(b"cache changed after validation")
    assert assets.installer.read_bytes() == b"signed-installer"
    assert assets.manifest.is_file()
