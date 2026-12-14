# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
import os
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules


repo_root = Path(SPECPATH).resolve().parents[1]
use_strip = sys.platform != "win32"

_DROPPED_MATPLOTLIB_PREFIXES = (
    "matplotlib/backends/web_backend",
    "matplotlib/mpl-data/sample_data",
    "matplotlib/mpl-data/fonts/afm",
    "matplotlib/mpl-data/fonts/pdfcorefonts",
    "matplotlib/mpl-data/plot_directive",
)
_EXCLUDED_UVICORN_TOKENS = (
    "uvloop",
    "httptools",
    "watchfiles",
    "websockets",
    "wsproto",
    "loops.auto",
    "protocols.http.auto",
)


def _keep_matplotlib_data(dest_path: str) -> bool:
    """Keep Agg runtime assets, DejaVuSans*.ttf, STIXGeneral.ttf, and LastResort*.ttf."""
    norm = dest_path.replace("\\", "/")
    for prefix in _DROPPED_MATPLOTLIB_PREFIXES:
        if norm == prefix or norm.startswith(f"{prefix}/"):
            return False
    ttf_prefix = "matplotlib/mpl-data/fonts/ttf/"
    if norm.startswith(ttf_prefix):
        filename = norm[len(ttf_prefix) :]
        return (
            (filename.startswith("DejaVuSans") and filename.endswith(".ttf"))
            or (filename.startswith("LastResort") and filename.endswith(".ttf"))
            or filename == "STIXGeneral.ttf"
            or filename.startswith("LICENSE_")
        )
    return True


def _deduplicate_macos_pil_dylibs(binaries, datas):
    """Promote PIL/.dylibs/* binaries to _internal/ root and drop PIL/.dylibs symlinks."""
    if sys.platform != "darwin":
        return binaries, datas
    pil_dylib_sources = {}
    for dest, src, kind in binaries:
        norm_dest = dest.replace("\\", "/")
        if norm_dest.startswith("PIL/.dylibs/") and kind == "BINARY":
            pil_dylib_sources[Path(norm_dest).name] = src
    if not pil_dylib_sources:
        return binaries, datas

    deduped_binaries = []
    seen_promoted = set()
    for dest, src, kind in binaries:
        norm_dest = dest.replace("\\", "/")
        if norm_dest.startswith("PIL/.dylibs/"):
            name = Path(norm_dest).name
            if kind == "BINARY" and name not in seen_promoted:
                deduped_binaries.append((name, src, "BINARY"))
                seen_promoted.add(name)
            continue
        if kind == "SYMLINK" and str(src).replace("\\", "/").startswith("PIL/.dylibs/"):
            continue
        if norm_dest in pil_dylib_sources:
            if norm_dest not in seen_promoted:
                deduped_binaries.append((norm_dest, pil_dylib_sources[norm_dest], "BINARY"))
                seen_promoted.add(norm_dest)
            continue
        deduped_binaries.append((dest, src, kind))

    deduped_datas = [
        entry
        for entry in datas
        if not (
            entry[2] == "SYMLINK"
            and str(entry[1]).replace("\\", "/").startswith("PIL/.dylibs/")
        )
    ]
    return deduped_binaries, deduped_datas


matplotlib_datas = [
    (src, dest_dir)
    for src, dest_dir in collect_data_files(
        "matplotlib",
        excludes=["tests", "tests/**", "testing", "testing/**"],
    )
    if _keep_matplotlib_data(f"{dest_dir.replace(chr(92), '/')}/{Path(src).name}")
]
matplotlib_binaries = collect_dynamic_libs("matplotlib")
uvicorn_submodules = collect_submodules(
    "uvicorn",
    filter=lambda name: not any(token in name for token in _EXCLUDED_UVICORN_TOKENS),
)

datas = [
    (str(repo_root / "templates"), "templates"),
    *matplotlib_datas,
]
hiddenimports = sorted(set([
    "ezdxf",
    "ezdxf.entities",
    "ezdxf.layouts",
    *uvicorn_submodules,
    "uvicorn.logging",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.lifespan.on",
    "pydantic.deprecated.decorator",
]))
excludes = [
    "pytest",
    "tkinter",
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
    "uvicorn.supervisors.watchfilesreload",
]

icon_path = os.getenv("CAD_APP_ICON")
icon = icon_path if icon_path and Path(icon_path).is_file() else None
version_file = repo_root / "packaging" / "windows" / "version_info.txt"

a = Analysis(
    [str(repo_root / "desktop" / "sidecar_entry.py")],
    pathex=[str(repo_root)],
    binaries=matplotlib_binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=1,
)
# Filter again after Analysis because PyInstaller's built-in hook-matplotlib.py
# appends the entire matplotlib/mpl-data tree, and bindepend adds PIL/.dylibs symlinks to a.datas.
a.datas = [entry for entry in a.datas if _keep_matplotlib_data(entry[0])]
a.binaries, a.datas = _deduplicate_macos_pil_dylibs(a.binaries, a.datas)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="forming_grinder_cad_sidecar",
    debug=False,
    bootloader_ignore_signals=False,
    strip=use_strip,
    upx=False,
    console=False,
    icon=icon,
    version=str(version_file) if os.name == "nt" and version_file.is_file() else None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=use_strip,
    upx=False,
    name="forming_grinder_cad_sidecar",
)
