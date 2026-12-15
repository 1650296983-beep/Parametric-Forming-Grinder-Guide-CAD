# Desktop packaging and signed GitHub/COS Releases

This document is the release runbook for **Parametric-Forming-Grinder-Guide-CAD**.
The desktop shell does not change CAD geometry or process rules: React remains
the UI, Python remains the only CAD business implementation, and every formal
DXF/DWG remains behind the existing release gate.

Version v1.1.6 repairs the narrow rectangular-preform section-height dimension
binding, uses UTF-8 for captured generator output on English Windows, and returns
report-backed release failures to the desktop.

Version v1.1.8 scales the wire-entry opening to 30% of final slot width, rounded
down to 0.01 mm and capped at each machine's original opening. It preserves the
fixed center R0.50 transitions and rejects intersecting reliefs. Wheel notches
are rebuilt from current cavity surfaces, including the upper crown projection
of same-R preforms; the final geometry participates in release validation.
Packaged smoke tests generate the original 3.03 mm / default 4-1 input with a
0.90 mm opening on both double-head machines, and require HTTP 422 for a still
incompatible 2.53 mm / default 4-1 input. The unpublished v1.1.7 build stopped
on a Windows test UTF-8 decoding error; v1.1.8 explicitly reads the report as
UTF-8. Existing published COS objects remain immutable. The subsequent UI redesign is local development after this release.

## Runtime architecture

1. Tauri enforces a single desktop instance.
2. It starts the PyInstaller **onedir** executable from its read-only resources.
3. The sidecar binds an OS-selected free port on `127.0.0.1` only, writes a
   one-use status file, and serves `/api/health`.
4. Tauri waits for a successful health response before exposing the API base
   URL to React. Production fetches never use the Vite proxy.
5. On quit, Tauri requests `/api/desktop/shutdown`, waits for graceful Uvicorn
   shutdown, and force-kills only as a fallback. The Settings page can restart
   an abnormally exited engine.
6. Windows release builds use the GUI subsystem, and both the Tauri process and
   Python sidecar run without a console window.

A completed validation rejection is an expected generation failure: the frozen
`generate-machine` child catches `ReleaseValidationError` and exits with code 1,
without a PyInstaller unhandled-exception dialog. The HTTP adapter reads the
persisted failure report even when the windowed process has no stderr, records
the task as failed, and returns the failed dimension text, point error and
tolerance to the existing failure view. Unexpected engine exceptions still
propagate after their traceback is saved in `logs/generator_error.log` for
windowed-runtime diagnostics. A rejected candidate is removed and cannot become
a formal DXF.
Generator stdout/stderr and the parent subprocess decoder use UTF-8 explicitly.
This includes English Windows hosts whose captured streams otherwise use
cp1252: printing a Chinese output filename after successful validation must not
raise `UnicodeEncodeError` or leave the desktop waiting on an exception dialog.
Rectangular block/relief incompatibility is also an expected rejection:
`BlockReliefGeometryError` exits normally. The shared profile builder checks
these constraints before the Web adapter can launch the frozen generator.

The localhost service has one local administrator and no login database,
password, session token, device authorization, offline licence, or remote
account control. It never uploads tasks, drawings, reports, previews, settings,
logs, or history.

## Windows development environment

Install:

- Windows 10/11 x64;
- Python 3.11 x64;
- Node.js 22;
- Rust stable MSVC through `rustup`;
- Visual Studio Build Tools with “Desktop development with C++” and Windows SDK;
- NSIS prerequisites installed automatically by Tauri as needed.

From PowerShell:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-packaging.txt
cd frontend
npm ci
cd ..
.\packaging\windows\build_windows.ps1 -Python .\.venv\Scripts\python.exe
```

The script checks versions, runs Python tests and all seven regressions, builds
and health-checks the onedir sidecar, builds/audits React, and creates the NSIS
installer. `-SkipTests` is for iterative local packaging only and must never be
used for a release.

Before configuring or exercising the signed release workflow, run the
`Validate Windows desktop package` workflow manually from the GitHub Actions
page on the proposed commit. It performs the same Python, regression, frontend,
PyInstaller, sidecar, and NSIS checks on `windows-latest`, but explicitly sets
`createUpdaterArtifacts=false`. It uploads the test Setup.exe, build summary,
and SHA-256 as a 14-day Actions Artifact. It has read-only repository
permissions, reads no signing Secrets, and cannot create or modify a Release.
The validation build also runs `smoke_sidecar.py --narrow-block`: it requires
both validation and generation endpoints to reject incompatible 2.53 mm / 4-1
inputs with HTTP 422, then requires formal DXFs with 0.90 mm openings and passing
definition-point audits for the 3.03 mm upper/upper and upper/lower fixtures.
Each packaged generation has a five-minute deadline and logs its elapsed time.
Failed Windows validation runs preserve the smoke task directory as a diagnostic
artifact, so a timeout can be checked against the actual DXF/report progress.

## Python sidecar build and smoke test

```bash
./.venv/bin/python -m pip install -r requirements-packaging.txt
./.venv/bin/python -m PyInstaller --noconfirm --clean \
  packaging/pyinstaller/forming_grinder_cad.spec
./.venv/bin/python scripts/smoke_sidecar.py \
  dist/forming_grinder_cad_sidecar/forming_grinder_cad_sidecar
```

Append `.exe` on Windows. The spec includes all `templates/` assets,
Matplotlib data/fonts, and required ezdxf/Uvicorn hidden imports. It uses
`console=False`; port discovery therefore uses a status file instead of stdout.
The smoke test uses a Chinese data path, verifies `/api/health`, and verifies
that the process exits.

## macOS local application

```bash
PYTHON_BIN=./.venv/bin/python ./packaging/macos/build_macos.sh
```

The local application is written to:

```text
src-tauri/target/release/bundle/macos/Forming Grinder CAD.app
```

This local build disables updater artifact creation because it is not a public
release. The script applies an ad-hoc signature to the complete bundle after
the Python sidecar is copied. It is not Developer-ID notarized; macOS may
require an explicit local Open action on another Mac.

Windows and macOS bundle icons must both be generated from
`frontend/public/favicon.svg`. Tauri must explicitly bundle
`src-tauri/icons/icon.ico` for Windows and `src-tauri/icons/icon.icns` for
macOS; a macOS bundle without `CFBundleIconFile` is invalid for release.

## Local user data

Windows mutable data is stored outside the installer:

```text
%LOCALAPPDATA%\FormingGrinderCAD\
  tasks\
  output\
  temp\
  logs\
  settings.json
```

macOS uses `~/Library/Application Support/FormingGrinderCAD/`. Source
development retains `output/web_tasks/`. `CAD_APP_DATA_ROOT` is available only
as a test/development override. On first desktop start, legacy
`output/web_tasks` directories are copied without deleting the originals or
overwriting same-named destination tasks. A migration marker prevents repeated
copies. Temp cleanup touches only `temp/`, never `tasks/` or `output/`.
Desktop task retention defaults to `0` (long-term retention); source development
keeps the historical 30-day default. An explicit positive
`CAD_TASK_RETENTION_DAYS` remains available for managed local deployments.

NSIS uses `currentUser` installation. Uninstalling, updating, or reinstalling
the application directory does not target `%LOCALAPPDATA%\FormingGrinderCAD`.
To verify preservation, create a task, record its task ID and file hashes,
upgrade/uninstall-reinstall, then confirm the same directory and hashes remain.

Generated DXF, DWG, PNG, JSON, and report files remain in the task directory
until the user explicitly deletes that task. The UI “另存为” action opens the
native save dialog, writes only to the user-selected destination, and displays
the completed path. Canceling the dialog leaves the task copy unchanged.

### Post-delivery storage compaction

Desktop builds default `storage_mode` to `compact` (configurable in Settings
under **存储与自动清理** or via `CAD_STORAGE_MODE=compact|full`; source/dev and
pytest default to `full`). Every generation still runs the full 13-step CAD
workflow and validation gate before any storage compaction runs:

- On `passed` tasks after scene extraction, completion persistence, and DWG
  export finish (and automatically once per sidecar startup in `_application_lifespan`
  when `storage_mode=compact`, including immediately after upgrading an older
  client), disposable debug DXF files are removed, and the formal `release.dxf`
  is removed **only when** a verified non-empty `.dwg` exists for that task
  (`dwg_export.generated` / `succeeded`, or a legacy matching-stem `.dwg`
  `>= 4096` bytes).
- If AutoCAD is unavailable or DWG export fails, `release.dxf` is preserved
  untouched.
- Running, failed, and interrupted tasks are never compacted so failed tasks
  always keep `debug.dxf` for diagnosis. `release.dwg`, `preview.png`,
  `*_report.json`, `*_dimension_definition_point_audit.json`, `input.json`,
  `task_status.json`, and `generation_progress.json` are always retained.
- Locked files (`PermissionError` on Windows) are skipped safely without
  failing startup or generation. Users can inspect live disk usage and trigger
  on-demand cleanup via Settings (**立即清理历史 DXF 与调试图** /
  `POST /api/settings/cleanup-storage`).

## AutoCAD detection and AC1021 conversion

Windows detection order is:

1. `CAD_AUTOCAD_CORE_CONSOLE`, then the path saved from Settings;
2. AutoCAD registry entries in HKLM/HKCU, including 32-bit registry locations;
3. `Program Files\Autodesk\AutoCAD 20xx\AcCoreConsole.exe`;
4. `AcCoreConsole` on `PATH`.

Automatically discovered installations are sorted newest first. macOS keeps
the existing `/Applications/Autodesk/AutoCAD *.app/.../AcCoreConsole` lookup.
Settings shows the selected version/path and lets the user choose a different
executable.

Conversion uses a subprocess argument array, a temporary staging directory,
hidden Windows console flags, and a 120-second timeout. It accepts only a DXF
whose report has `release_allowed=true`; it requires a non-empty output and an
`AC1021` header. A missing/failing AutoCAD installation records a readable
reason while leaving the validated DXF available.

## Update signing keys

Generate a key pair once on a trusted machine:

```bash
cd frontend
npx tauri signer generate --write-keys /secure/offline/FormingGrinderCAD.key
```

Commit only the `.pub` content to `plugins.updater.pubkey` in
`src-tauri/tauri.conf.json`. Never commit the private key, password, PFX, PAT,
or GitHub token. This workspace's encrypted private key is stored locally at
`/Users/wrd/.tauri/FormingGrinderCAD.key`; its password is in the macOS Keychain
service `FormingGrinderCAD-Tauri-Updater`. Move/backup both to approved secure
storage before the first public release.

Configure repository Secrets:

- `TAURI_SIGNING_PRIVATE_KEY` — complete encrypted private-key content;
- `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` — its password;
- optional `WINDOWS_CERTIFICATE` — base64 PFX for Authenticode;
- optional `WINDOWS_CERTIFICATE_PASSWORD` — PFX password.
- `TENCENT_COS_SECRET_ID` — dedicated `cad-release-publisher` sub-user key ID;
- `TENCENT_COS_SECRET_KEY` — matching sub-user secret key.

Configure repository Variables:

- `TENCENT_COS_BUCKET=forming-grinder-guide-cad-1424134622`;
- `TENCENT_COS_REGION=ap-shanghai`.

The COS publisher must not use a root-account key. Its CAM policy is limited to
`cos:PutObject` on:

```text
qcs::cos:ap-shanghai:uid/1424134622:forming-grinder-guide-cad-1424134622/updates/*
```

The bucket remains private. Its bucket Policy grants anonymous read operations
only on `updates/*`; anonymous listing and every write/delete operation remain
forbidden. The release workflow uses the simple PUT Object API, so the publisher
does not need bucket-list, multipart-upload, delete, ACL, or bucket-management
permissions.

Losing the updater private key is not recoverable for installed clients: a new
key cannot sign an update trusted by them. Restore the backed-up key or ship a
manually installed replacement client through an independently trusted channel.

### v1.0.2 updater trust bridge

The v1.0.0/v1.0.1 configuration contained the correct Ed25519 public-key bytes
but one incorrect byte in its Minisign key ID. Those clients therefore reject a
normal signature before cryptographic verification. The published v1.0.1
signature metadata was corrected to the embedded legacy ID and independently
verified against the unchanged installer. The v1.0.2 workflow is the only
release allowed to repeat that compatibility patch; v1.0.2 itself embeds the
correct key ID, and v1.0.3 and later use normal Tauri signatures.

Legacy clients also exited through the updater before their normal sidecar
shutdown event ran. v1.0.2 therefore includes an NSIS pre-install fallback that
terminates only `forming_grinder_cad_sidecar.exe` before files are copied. The
v1.0.2 UI first requests graceful engine shutdown, so the installer fallback is
normally a no-op and exists only to bridge older installed clients.

Before stopping the old engine, `NSIS_HOOK_PREINSTALL` checks for both
`sidecar\forming_grinder_cad_sidecar.exe` and
`sidecar\_internal\templates\triple_single_down_up\config.yaml` under the
chosen installation directory. If either is missing, the hook skips cleanup.
For a recognized installation the hook removes only the PyInstaller
`sidecar\_internal` runtime before extraction. Sibling files in `sidecar`
are preserved. This clears obsolete Python packages such as `websockets`
and `httptools`. The engine also explicitly pins `loop="asyncio"`,
`http="h11"`, `ws="none"`, and `lifespan="on"`.

The release workflow now fails if Tauri cannot patch the bundle type, if the
signing private key does not match the configured public key, or if `rsign`
cannot independently verify the actual installer. `scripts/check_versions.py`
also rejects a public-key comment/body ID mismatch. Never remove these checks
to make a release pass.

## Signed one-click update flow

`bundle.createUpdaterArtifacts=true` makes Tauri sign updater artifacts. The
Windows client checks the Tencent COS `latest.json` first, displays version,
notes, date and progress, verifies the signature with the committed public key,
installs, and relaunches. GitHub remains the secondary endpoint and public
source of record. Offline/update failures never stop local CAD work and never
remove the old version. Unsigned or invalidly signed installers are rejected by
the official updater plugin.

The configured endpoints, in order, are:

```text
https://forming-grinder-guide-cad-1424134622.cos.ap-shanghai.myqcloud.com/updates/stable/latest.json
https://github.com/1650296983-beep/Parametric-Forming-Grinder-Guide-CAD/releases/latest/download/latest.json
```

Anonymous GitHub Release downloads require a public repository (or a public
binary-release repository). For a private source repository, publish binaries
to a separate public release repository or build a secure download service.
Never embed a GitHub PAT in the client.

The primary COS publication path runs from a trusted local Mac after a stable
GitHub Release is published. GitHub-hosted runners are not used automatically
because their cross-border upload to Shanghai COS can stall. The local publisher
verifies the GitHub checksums, generates a deterministic COS-specific manifest,
then publishes in this order:

```text
updates/releases/vX.Y.Z/<signed installer>
updates/releases/vX.Y.Z/<signed installer>.sig
updates/releases/vX.Y.Z/latest.json
updates/stable/latest.json
```

Each versioned object is downloaded anonymously and compared byte-for-byte
before stable promotion. Existing versioned content may be reused only when its
SHA-256 and length match; different content is never overwritten. The publisher
also refuses to replace the stable manifest with an older version. The stable
manifest is uploaded last with no-cache headers, so clients never receive a
manifest that points at an unavailable installer.

The mirror needs no account system or task-data service: Tauri still verifies
the installer with the public key embedded in the client. Do not use an
untrusted third-party GitHub proxy as an update endpoint.

Version `v1.0.3` is the endpoint bootstrap release. Clients already running
`v1.0.2` still know only the GitHub endpoint, so they must obtain `v1.0.3`
through GitHub or one manual installation. After `v1.0.3` is installed, future
checks use COS first.

### One-command local COS publication

Store the dedicated `cad-release-publisher` credentials once in the macOS
Keychain. Enter both values at the local hidden prompts; never paste them into
source code or a Codex conversation:

```bash
./scripts/configure_cos_publisher_keychain.sh
```

Before publishing, run a no-write rehearsal:

```bash
./scripts/publish_cos_release_local.sh v1.1.6 --dry-run
```

Publish the approved stable release with one command:

```bash
./scripts/publish_cos_release_local.sh v1.1.6
```

Omit the tag only when intentionally publishing the latest non-draft,
non-prerelease GitHub Release. The wrapper installs the pinned COS SDK into the
existing `.venv` when needed. The Python publisher obtains credentials from
`TENCENT_COS_SECRET_ID` and `TENCENT_COS_SECRET_KEY` first, then falls back to
the macOS Keychain. It never prints either value.

The command downloads the installer, updater signature, GitHub `latest.json`,
and `SHA256SUMS.txt`. Each attempt has a 600-second timeout by default.
The GitHub CLI inherits the macOS system HTTP/HTTPS proxy. COS uploads and
verification use a direct connection.

Both normal publication and `--dry-run` require SHA-256 entries for the exact
versioned installer, its `.sig` file and `latest.json`. With `--assets-dir <dir>`,
the publisher downloads only the selected GitHub Release's `SHA256SUMS.txt`
after fetching release metadata. It compares this list with the cached one
and verifies private copies of all three assets against the published hashes.
This reuses the installer verified by `rsign` in the release workflow. Missing
entries, mismatches, and inconsistent signature metadata stop publication.

The publisher uses the GitHub publication timestamp for the COS manifest,
uploads immutable versioned objects, checks their SHA-256 hashes and lengths
through anonymous downloads, and promotes `updates/stable/latest.json` last.
Existing identical objects are reused. Different content under the same
version, stable downgrades, unsigned installers, drafts, and prereleases
are rejected.

`.github/workflows/publish-cos-mirror.yml` remains available only as an explicit
manual recovery dispatch. It does not run automatically when a Release is
published.

## Versioning and publishing

From v1.2.7, the Windows release workflow runs full verification and signed
installer construction in parallel. From v1.3.2, the Windows workflows also run
`pytest` in parallel via `pytest-xdist` (`-n auto --dist worksteal`), execute
all seven machine regressions concurrently in `scripts/run_regression_tests.py`
(with `--jobs 1` available for sequential debugging), share Cargo build caches
via `Swatinem/rust-cache@v2` (`shared-key: "tauri-windows-release"`), cache the
pinned `rsign2` verifier binary, and add ephemeral runner Windows Defender
exclusions for workspace, Cargo, and temp directories. The publish job requires
both jobs to succeed, rechecks transferred SHA-256 checksums, then creates the
draft Release. Full Python tests, seven-machine regressions, frontend
tests/audit, packaged engine smoke tests, updater signature verification and
provenance remain gates.

Versions must agree in `frontend/package.json`, `src-tauri/tauri.conf.json`,
`src-tauri/Cargo.toml`, and `desktop/version.py`:

```bash
./.venv/bin/python scripts/check_versions.py --tag v1.0.0
```

Use SemVer: patch for compatible fixes, minor for compatible features, major
for breaking changes. Stable updates are tag-triggered; normal pushes and PRs
never publish a customer update.

First release steps:

1. Securely back up the updater private key and password.
2. Add required GitHub Secrets, COS Secrets/Variables, and optionally
   Authenticode Secrets.
3. Confirm the repository or binary release repository is publicly readable.
4. Run all acceptance commands below on a clean commit.
5. Manually run `Validate Windows desktop package` for that commit, download
   the Actions Artifact, verify its SHA-256, and complete the Windows VM checks.
6. Confirm `scripts/check_versions.py --tag v1.0.0` succeeds.
7. Commit the single desktop-release change; do not change `expected_*` files.
8. Create and push only the approved tag:

   ```bash
   git tag -a v1.0.0 -m "Forming Grinder CAD v1.0.0"
   git push origin v1.0.0
   ```

9. The Windows workflow checks the exact tag SHA, then creates a **draft**
   Release. Inspect test summary, attestation, `SHA256SUMS.txt`, installer,
   signature, and `latest.json` before publishing the draft.
10. Publish the approved GitHub Release, run
    `./scripts/publish_cos_release_local.sh vX.Y.Z --dry-run`, then run the same
    command without `--dry-run`. Require its summary to show the signed
    installer, signature, versioned manifest, and stable manifest in that order.
11. On a clean Windows test VM, install, create a task, test no-update/offline,
   publish a signed test update if available, update, and confirm task hashes.
12. If COS publication fails, keep the GitHub Release available but diagnose the
    mirror before treating the release as the normal mainland update path.

## Rollback

Do not replace files under an existing tag or COS version directory. If a
release is faulty, mark it as non-latest, publish a new higher patch version
containing the reverted code, and let clients update normally. The COS
publisher rejects downgrades and same-version content changes. If installation
itself is broken, keep the previous installer available and provide its
SHA-256; users can reinstall it without deleting LocalAppData.

## SmartScreen and code signing

Updater signatures prove update authenticity to Tauri but do not establish
Windows publisher reputation. Without optional Authenticode Secrets, internal
test packages can be built but Windows SmartScreen may show an unknown-publisher
warning. Use an organization-controlled code-signing certificate for customer
distribution. The workflow imports it temporarily and lets Tauri sign during
bundling, before updater signatures are generated.

## Acceptance commands

```bash
./.venv/bin/python -m pytest
./.venv/bin/python scripts/run_regression_tests.py
./scripts/verify_clean_checkout.sh
cd frontend && npm ci && npm run build && npm audit --audit-level=low
```

Windows-only acceptance also includes the PyInstaller/sidecar smoke test, NSIS
build/install, Chinese Windows user name, read-only install directory, mocked
AutoCAD unit tests, signed update scenarios, restart, and LocalAppData survival.
GitHub Actions supplies build evidence, but installer/update UI scenarios still
require a clean Windows VM before publishing.

## Troubleshooting

- **Engine did not start:** use “重启本地 CAD 引擎”; inspect LocalAppData logs;
  check antivirus quarantine and sidecar resource completeness.
- **Port conflict:** ports are dynamic; a conflict usually indicates endpoint
  security software blocking localhost rather than another process on port 8000.
- **No DWG:** confirm AutoCAD is installed, reselect `AcCoreConsole.exe`, and
  keep using the validated DXF while conversion is diagnosed.
- **Cannot find an exported file:** use “另存为” on the generation result or
  history task. The native dialog chooses the destination and the row then
  displays the complete saved path.
- **Console window appears:** confirm the installer came from a release build;
  debug builds intentionally retain a console, while NSIS validation/release
  builds compile the Tauri entry point as a Windows GUI application.
- **Updater offline:** CAD remains available; check the COS stable endpoint,
  then the GitHub Release endpoint, and retry after connectivity is restored.
- **Signature error:** do not bypass it. Verify `latest.json`, `.sig`, public key,
  release asset URL, and signing Secret pairing.
- **SmartScreen warning:** configure Authenticode; updater signing alone does not
  remove Windows reputation warnings.
- **Missing history after upgrade:** inspect `%LOCALAPPDATA%\FormingGrinderCAD\tasks`
  before taking action; do not clear or reinstall over that directory.
