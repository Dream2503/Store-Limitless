# -*- mode: python ; coding: utf-8 -*-

import ast
import os
from pathlib import Path
from typing import Any

from PyInstaller.utils.hooks import collect_all, copy_metadata

ROOT: Path = Path(SPECPATH).resolve()
FRONTEND_DIST: Path = ROOT / "frontend" / "dist"
BUILD_CORE_ROOT: Path = Path(os.environ.get("STORELIMITLESS_BUILD_CORE_ROOT", str(ROOT))).resolve()
CONFIG_SOURCE = BUILD_CORE_ROOT / "core" / "config.py"
if not CONFIG_SOURCE.is_file():
    raise FileNotFoundError(f"Isolated core package is missing: {CONFIG_SOURCE}")

EXPECTED_HOST = os.environ.get("STORELIMITLESS_BUILD_HOST", "").strip().upper()
if EXPECTED_HOST not in {"LOCAL", "CLOUD"}:
    raise RuntimeError("STORELIMITLESS_BUILD_HOST must be set to LOCAL or CLOUD by the desktop builder.")

config_tree = ast.parse(CONFIG_SOURCE.read_text(encoding="utf-8"))
configured_hosts = [
    node.value.value
    for node in ast.walk(config_tree)
    if isinstance(node, ast.AnnAssign)
    and isinstance(node.target, ast.Name)
    and node.target.id == "HOST"
    and isinstance(node.value, ast.Constant)
    and isinstance(node.value.value, str)
]
if configured_hosts != [EXPECTED_HOST]:
    raise RuntimeError(
        f"Refusing to build HOST={EXPECTED_HOST}: isolated config {CONFIG_SOURCE} declares {configured_hosts!r}."
    )

ENTRY_SCRIPT = BUILD_CORE_ROOT / "core" / "main.py"
if not ENTRY_SCRIPT.is_file():
    raise FileNotFoundError(f"Isolated application entry point is missing: {ENTRY_SCRIPT}")

INCLUDE_FRONTEND: bool = os.environ.get("INCLUDE_FRONTEND", "1") == "1"
frontend_datas: list[tuple[str, str]] = []

if INCLUDE_FRONTEND:
    if not FRONTEND_DIST.is_dir():
        raise FileNotFoundError(f"Frontend build not found: {FRONTEND_DIST}\nBuild it first with: cd frontend && npm install && npm run build")

    frontend_datas = [
        (str(path), str(Path("frontend") / "dist" / path.relative_to(FRONTEND_DIST).parent),) for path in FRONTEND_DIST.rglob("*") if path.is_file()
    ]

gdown_datas: list[tuple[str, str]]
gdown_binaries: list[tuple[str, str]]
gdown_hiddenimports: list[str]
gdown_datas, gdown_binaries, gdown_hiddenimports = collect_all("gdown")
gdown_datas += copy_metadata("gdown")

playwright_datas: list[tuple[str, str]]
playwright_binaries: list[tuple[str, str]]
playwright_hiddenimports: list[str]
playwright_datas, playwright_binaries, playwright_hiddenimports = collect_all("playwright")
playwright_datas += copy_metadata("playwright")
libtorrent_datas: list[tuple[str, str]]
libtorrent_binaries: list[tuple[str, str]]
libtorrent_hiddenimports: list[str]
libtorrent_datas, libtorrent_binaries, libtorrent_hiddenimports = collect_all("libtorrent")
libtorrent_datas += copy_metadata("libtorrent")

# The Windows libtorrent wheel depends on OpenSSL DLLs supplied by the
# libtorrent-windows-dll companion package. collect_all("libtorrent") above
# gathers those DLLs from the shared libtorrent package namespace as binaries.

a: Any = Analysis(
    [str(ENTRY_SCRIPT)],
    pathex=[str(BUILD_CORE_ROOT), str(ROOT)],
    binaries=gdown_binaries + libtorrent_binaries + playwright_binaries,
    datas=frontend_datas + gdown_datas + libtorrent_datas + playwright_datas,
    hiddenimports=["passlib.handlers.bcrypt", "uvicorn.lifespan.on", "uvicorn.lifespan.off"] + gdown_hiddenimports + libtorrent_hiddenimports + playwright_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)

pyz: Any = PYZ(a.pure)

exe: Any = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="StoreLimitlessServer",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
