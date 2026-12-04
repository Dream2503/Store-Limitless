#!/usr/bin/env python3
"""Build an installable StoreLimitless Android APK from the local env.py.

The environment file is parsed as Python source. Only literal assignments are
accepted, so expressions and imported values are never executed on the host.
Generated Android build files are kept in the repository-level build directory.
"""

from __future__ import annotations

import ast
import filecmp
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ANDROID_DIR = ROOT / "android"
ENV_FILE = ROOT / "core" / "utils" / "env.py"
# Keep generated metadata and incremental Gradle outputs in a persistent,
# isolated workspace that normal builds never clean.
BUILD_DIR = ROOT / "build" / "android"
# Android Gradle Plugin writes APK outputs to the repository-level Gradle build dir.
GRADLE_BUILD_DIR = BUILD_DIR / "gradle"
ANDROID_FRONTEND_WORKSPACE = BUILD_DIR / "frontend"
GENERATED_ASSETS = BUILD_DIR / "generated" / "mobile-assets"
GENERATED_RUNTIME_ASSETS = GENERATED_ASSETS / "runtime"
GENERATED_CONFIG = GENERATED_RUNTIME_ASSETS / "mobile-env.json"
CA_CERT_SOURCE = ANDROID_DIR / "app" / "src" / "main" / "res" / "raw" / "prod_ca_2021.crt"
GENERATED_CA_CERT = GENERATED_RUNTIME_ASSETS / "postgres-ca.crt"
GENERATED_BUILD_INFO = GENERATED_RUNTIME_ASSETS / "build-info.json"
APK_OUTPUT_DIR = ROOT / "build" / "releases" / "android"
APK_OUTPUT = APK_OUTPUT_DIR / "StoreLimitless.apk"

STRING_KEYS = (
    "DATABASE_URL",
    "SECRET_KEY",
    "GOOGLE_API_KEY",
    "DISCORD_TOKEN",
)
LIST_KEYS = (
    "DISCORD_FILE_DUMP_IDS",
)
ALL_KEYS = STRING_KEYS + LIST_KEYS


class EnvLiteralVisitor(ast.NodeVisitor):
    """Collect supported module constants without executing env.py."""

    def __init__(self) -> None:
        self.values: dict[str, Any] = {}

    def _record(self, target: ast.expr, value_node: ast.expr | None) -> None:
        if not isinstance(target, ast.Name) or target.id not in ALL_KEYS or value_node is None:
            return
        try:
            value = ast.literal_eval(value_node)
        except (ValueError, TypeError, SyntaxError):
            return
        if isinstance(value, (str, list, int)) and not isinstance(value, bool):
            self.values[target.id] = value

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._record(node.target, node.value)
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self._record(target, node.value)
        self.generic_visit(node)


def load_environment() -> dict[str, str | list[int]]:
    if not ENV_FILE.is_file():
        raise SystemExit(f"Environment file not found: {ENV_FILE}")

    try:
        source = ENV_FILE.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(ENV_FILE))
    except (OSError, SyntaxError) as error:
        raise SystemExit(f"Could not parse {ENV_FILE}: {error}") from error

    visitor = EnvLiteralVisitor()
    visitor.visit(tree)
    found = visitor.values

    # Optional environment values are included with safe empty defaults.
    config: dict[str, str | list[int]] = {
        "GOOGLE_API_KEY": "",
        "DISCORD_TOKEN": "",
        "DISCORD_FILE_DUMP_IDS": [],
    }

    missing = [key for key in ("DATABASE_URL", "SECRET_KEY") if key not in found]
    if missing:
        names = ", ".join(missing)
        raise SystemExit(
            f"Missing literal assignment(s) in {ENV_FILE}: {names}. "
            "Use assignments such as DATABASE_URL: str = \"postgresql://...\" "
            "and SECRET_KEY: str = \"...\". Dynamic os.environ.get(...) "
            "expressions are not extracted."
        )

    for key in STRING_KEYS:
        if key in found:
            if not isinstance(found[key], str):
                raise SystemExit(f"{key} must be assigned a quoted string in {ENV_FILE}.")
            config[key] = found[key].strip()

    for key in LIST_KEYS:
        if key in found:
            ids = found[key]
            if (not isinstance(ids, list) or not ids
                    or any(type(cid) is not int or cid <= 0 for cid in ids)
                    or len(set(ids)) != len(ids)):
                raise SystemExit(f"{key} must be a nonempty list of unique positive integers in {ENV_FILE}.")
            config[key] = ids

    database_url = str(config["DATABASE_URL"])
    secret_key = str(config["SECRET_KEY"])
    has_discord = bool(config["DISCORD_TOKEN"] and config["DISCORD_FILE_DUMP_IDS"])

    if not database_url.startswith(("postgresql://", "postgres://")):
        raise SystemExit("DATABASE_URL must be a PostgreSQL connection URL.")
    if len(secret_key) < 32:
        raise SystemExit("SECRET_KEY must contain at least 32 characters.")
    if not has_discord:
        raise SystemExit("Configure DISCORD_TOKEN and a nonempty DISCORD_FILE_DUMP_IDS list in core/utils/env.py.")

    return config



def resolve_android_version() -> tuple[int, str]:
    """Reuse the Android versionCode for identical inputs; advance it on source changes."""
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    state_file = BUILD_DIR / "android-version-code.txt"
    fingerprint_file = BUILD_DIR / "android-version-fingerprint.txt"
    configured_code = os.environ.get("ANDROID_VERSION_CODE", "").strip()
    version_name = os.environ.get("ANDROID_VERSION_NAME", "0.3.3").strip()
    if not version_name or "\n" in version_name or "\r" in version_name:
        raise SystemExit("ANDROID_VERSION_NAME must be a non-empty single-line string.")
    source_fingerprint = hashlib.sha256(
        (android_source_fingerprint() + "\n" + version_name).encode("utf-8")
    ).hexdigest()

    try:
        previous_code = int(state_file.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        previous_code = 0
    try:
        previous_fingerprint = fingerprint_file.read_text(encoding="ascii").strip()
    except OSError:
        previous_fingerprint = ""

    if configured_code:
        try:
            version_code = int(configured_code)
        except ValueError as error:
            raise SystemExit("ANDROID_VERSION_CODE must be a positive integer.") from error
    elif previous_code >= 5 and previous_fingerprint == source_fingerprint:
        # A no-op build keeps the same Gradle input and can reuse the existing APK.
        version_code = previous_code
    else:
        # Seconds since 2020-01-01 remain comfortably inside Android's
        # 2,100,000,000 versionCode limit for decades. Also stay above the
        # previous version even when several source changes happen quickly.
        timestamp_code = int(time.time()) - 1_577_836_800
        version_code = max(timestamp_code, previous_code + 1, 5)

    if not 1 <= version_code <= 2_100_000_000:
        raise SystemExit(
            f"Android versionCode {version_code} is outside the supported range 1..2100000000."
        )

    state_file.write_text(f"{version_code}\n", encoding="ascii")
    fingerprint_file.write_text(source_fingerprint + "\n", encoding="ascii")
    return version_code, version_name


def write_text_if_changed(path: Path, content: str, encoding: str = "utf-8") -> None:
    """Write generated inputs only when their contents actually change."""
    if path.is_file():
        try:
            if path.read_text(encoding=encoding) == content:
                return
        except (OSError, UnicodeDecodeError):
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding=encoding)


def fingerprint_sources(paths: list[Path]) -> str:
    """Hash source files deterministically, including their relative paths."""
    digest = hashlib.sha256()
    files: list[Path] = []
    for path in paths:
        if path.is_file():
            files.append(path)
        elif path.is_dir():
            files.extend(
                item for item in path.rglob("*")
                if item.is_file() and "__pycache__" not in item.parts and item.suffix.lower() in {
                    ".py", ".js", ".jsx", ".ts", ".tsx", ".css", ".json", ".html",
                    ".kt", ".java", ".xml", ".kts", ".gradle", ".properties",
                    ".toml", ".yaml", ".yml", ".svg", ".png", ".jpg", ".jpeg",
                    ".webp", ".ico", ".woff", ".woff2", ".ttf", ".otf", ".mp4", ".webm",
                    ".webmanifest", ".txt", ".crt", ".pem", ".pro", ".gif", ".avif",
                    ".mp3", ".wav", ".ogg", ".aac", ".sql", ".sh",
                }
            )
    for file_path in sorted(set(files), key=lambda item: item.relative_to(ROOT).as_posix()):
        relative = file_path.relative_to(ROOT).as_posix().encode("utf-8")
        contents = file_path.read_bytes()
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        digest.update(len(contents).to_bytes(8, "big"))
        digest.update(contents)
    return digest.hexdigest()


def android_source_fingerprint() -> str:
    """Fingerprint every source/configuration input that determines the Android APK."""
    return fingerprint_sources([
        ROOT / "backend",
        ROOT / "core",
        ROOT / "android" / "app" / "src" / "main" / "python",
        ROOT / "android" / "app" / "src" / "main" / "java",
        ROOT / "android" / "app" / "src" / "main" / "res",
        ROOT / "android" / "app" / "src" / "main" / "AndroidManifest.xml",
        ROOT / "android" / "app" / "src" / "main" / "res" / "raw" / "prod_ca_2021.crt",
        ROOT / "android" / "app" / "build.gradle.kts",
        ROOT / "android" / "app" / "proguard-rules.pro",
        ROOT / "android" / "build.gradle.kts",
        ROOT / "android" / "settings.gradle.kts",
        ROOT / "android" / "gradle.properties",
        ROOT / "android" / "gradle",
        ROOT / "android" / "build_android.py",
        ROOT / "scripts" / "internal" / "build-android.sh",
        ANDROID_DIR / "requirements-mobile.txt",
        ROOT / "frontend" / "src",
        ROOT / "frontend" / "public",
        ROOT / "frontend" / "package.json",
        ROOT / "frontend" / "package-lock.json",
        ROOT / "frontend" / "index.html",
        ROOT / "frontend" / "vite.config.js",
    ])


def write_build_info(version_code: int, version_name: str) -> dict[str, Any]:
    """Write immutable runtime identities into the APK before Gradle packages it."""
    backend_fingerprint = fingerprint_sources([
        ROOT / "backend",
        ROOT / "core",
        ROOT / "android" / "app" / "src" / "main" / "python",
        ROOT / "android" / "app" / "src" / "main" / "java",
        ROOT / "android" / "app" / "src" / "main" / "res",
        ROOT / "android" / "app" / "src" / "main" / "AndroidManifest.xml",
        ROOT / "android" / "app" / "build.gradle.kts",
        ROOT / "android" / "build.gradle.kts",
        ROOT / "android" / "settings.gradle.kts",
        ANDROID_DIR / "requirements-mobile.txt",
    ])
    frontend_fingerprint = fingerprint_sources([
        ROOT / "frontend" / "src",
        ROOT / "frontend" / "public",
        ROOT / "frontend" / "package.json",
        ROOT / "frontend" / "package-lock.json",
        ROOT / "frontend" / "index.html",
        ROOT / "frontend" / "vite.config.js",
    ])
    info = {
        "schema": 1,
        "versionCode": version_code,
        "versionName": version_name,
        "backendFingerprint": backend_fingerprint,
        "frontendFingerprint": frontend_fingerprint,
    }
    write_text_if_changed(
        GENERATED_BUILD_INFO,
        json.dumps(info, indent=2, sort_keys=True) + "\n",
    )
    try:
        GENERATED_BUILD_INFO.chmod(0o600)
    except OSError:
        pass
    return info


def prepare_android_frontend_workspace() -> Path:
    """Mirror frontend sources without deleting the cached node_modules or dist output."""

    source = ROOT / "frontend"
    destination = ANDROID_FRONTEND_WORKSPACE
    if not (source / "package.json").is_file() or not (source / "package-lock.json").is_file():
        raise SystemExit("The frontend source or lockfile is missing.")

    destination.mkdir(parents=True, exist_ok=True)
    ignored_parts = {
        "node_modules", "dist", ".git", ".vercel", "coverage",
        ".cache", "__pycache__",
    }
    current_sources: dict[str, Path] = {}
    # Prune ignored directories before walking them so node_modules and dist
    # are not recursively scanned just to be discarded from the mirror.
    for current_root, directories, filenames in os.walk(source):
        directories[:] = sorted(name for name in directories if name not in ignored_parts)
        current_directory = Path(current_root)
        for filename in filenames:
            source_file = current_directory / filename
            relative = source_file.relative_to(source)
            if relative.name.startswith(".env") or relative.suffix in {".log", ".pyc", ".pyo"}:
                continue
            current_sources[relative.as_posix()] = source_file

    # This manifest owns only mirrored source files. Generated dist output,
    # node_modules, Gradle caches, and any unrelated user files are never
    # candidates for cleanup.
    manifest = destination / ".storelimitless-source-manifest.json"
    try:
        previous_sources = set(json.loads(manifest.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError, TypeError):
        previous_sources = set()

    current_names = set(current_sources)
    for relative_name in previous_sources - current_names:
        stale_file = destination / relative_name
        try:
            stale_file.resolve().relative_to(destination.resolve())
        except (OSError, ValueError):
            continue
        if stale_file.is_file() or stale_file.is_symlink():
            stale_file.unlink(missing_ok=True)
            parent = stale_file.parent
            while parent != destination:
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent

    for relative_name, source_file in current_sources.items():
        target = destination / relative_name
        target.parent.mkdir(parents=True, exist_ok=True)
        # Keep the existing destination timestamp when contents are unchanged,
        # allowing Gradle's incremental input checks to remain up-to-date.
        if target.is_file() and filecmp.cmp(source_file, target, shallow=False):
            continue
        shutil.copy2(source_file, target)

    manifest.write_text(
        json.dumps(sorted(current_names), ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return destination

def main() -> int:
    if sys.version_info < (3, 10):
        raise SystemExit("Python 3.10 or newer is required.")

    gradle = os.environ.get("GRADLE_CMD") or shutil.which("gradle")
    if not gradle:
        raise SystemExit(
            "Gradle was not found on PATH. Install Gradle 8.13 and ensure "
            "'gradle --version' works in this terminal."
        )

    config = load_environment()
    GENERATED_RUNTIME_ASSETS.mkdir(parents=True, exist_ok=True)
    # Keep any legacy generated files untouched. Gradle packages only the
    # runtime asset paths configured explicitly in android/app/build.gradle.kts.
    if not CA_CERT_SOURCE.is_file():
        raise SystemExit(f"Supabase root CA source file is missing: {CA_CERT_SOURCE}")
    try:
        certificate_bytes = CA_CERT_SOURCE.read_bytes()
        certificate_text = certificate_bytes.decode("ascii").strip() + "\n"
        if not certificate_text.startswith("-----BEGIN CERTIFICATE-----") or not certificate_text.endswith("-----END CERTIFICATE-----\n"):
            raise ValueError("The file does not contain a PEM certificate.")
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise SystemExit(f"Invalid Supabase root CA certificate at {CA_CERT_SOURCE}: {error}") from error

    write_text_if_changed(
        GENERATED_CONFIG,
        json.dumps(config, indent=2, ensure_ascii=False) + "\n",
    )
    write_text_if_changed(GENERATED_CA_CERT, certificate_text, encoding="ascii")
    try:
        GENERATED_CONFIG.chmod(0o600)
    except OSError:
        pass

    print("==> Read Android configuration from core/utils/env.py")
    print("==> Bundling keys: " + ", ".join(sorted(config.keys())))
    version_code, version_name = resolve_android_version()
    build_info = write_build_info(version_code, version_name)
    print(f"==> Android version: {version_name} (versionCode {version_code})")
    print(f"==> Backend fingerprint: {build_info['backendFingerprint']}")
    print(f"==> Frontend fingerprint: {build_info['frontendFingerprint']}")
    frontend_workspace = prepare_android_frontend_workspace()
    print(f"==> Android frontend workspace: {frontend_workspace}")
    gradle_tasks = ["assembleRelease"]
    # Force regeneration when diagnosing a stale packaged Python module without
    # deleting the user's build outputs, SDK downloads or app data.
    force_rebuild = os.environ.get("STORELIMITLESS_ANDROID_REBUILD", "").strip() == "1"
    if force_rebuild:
        print("==> Rebuilding Android tasks without reusing Gradle build-cache entries")
    else:
        print("==> Performing an incremental Gradle build; existing outputs and caches are retained")

    subprocess.run(
        [
            gradle,
            "--project-cache-dir", str(BUILD_DIR / "project-cache"),
            "--stacktrace",
            "--no-daemon",
            "--parallel",
            *(["--rerun-tasks", "--no-build-cache"] if force_rebuild else ["--build-cache"]),
            f"-PstorelimitlessVersionCode={version_code}",
            f"-PstorelimitlessVersionName={version_name}",
            *gradle_tasks,
        ],
        cwd=ANDROID_DIR,
        check=True,
    )

    apk_candidates = (
        GRADLE_BUILD_DIR / "outputs" / "apk" / "release" / "app-release.apk",
        GRADLE_BUILD_DIR / "outputs" / "apk" / "release" / "app-release-unsigned.apk",
    )
    apk = next((candidate for candidate in apk_candidates if candidate.is_file()), None)
    if apk is None:
        raise SystemExit(
            "Gradle completed, but the release APK was not found under "
            "build/outputs/apk/release/."
        )

    with zipfile.ZipFile(apk) as archive:
        names = set(archive.namelist())
        if "assets/runtime/mobile-env.json" not in names:
            raise SystemExit(
                "The APK is missing assets/runtime/mobile-env.json. Check the generated "
                "asset source directory in android/app/build.gradle.kts."
            )
        build_info_asset = "assets/runtime/build-info.json"
        if build_info_asset not in names:
            raise SystemExit(
                f"The APK is missing {build_info_asset}; runtime update verification cannot be trusted."
            )
        packaged_build_info = json.loads(archive.read(build_info_asset))
        if packaged_build_info != build_info:
            raise SystemExit("The APK runtime build identity does not match the source fingerprints.")
        certificate_asset = "assets/runtime/postgres-ca.crt"
        if certificate_asset not in names:
            raise SystemExit(
                f"The APK is missing {certificate_asset}. Check the generated "
                "asset source directory in android/app/build.gradle.kts."
            )
        if archive.read(certificate_asset) != GENERATED_CA_CERT.read_bytes():
            raise SystemExit(
                "The Supabase root CA in the APK does not match the source certificate."
            )

    APK_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if not APK_OUTPUT.is_file() or not filecmp.cmp(apk, APK_OUTPUT, shallow=False):
        shutil.copy2(apk, APK_OUTPUT)
        print(f"Updated APK artifact: {APK_OUTPUT}")
    else:
        print("Reusing the unchanged build/releases/android/StoreLimitless.apk artifact.")
    print()
    print("Build complete.")
    print(f"APK: {APK_OUTPUT}")
    print(f"Size: {APK_OUTPUT.stat().st_size / (1024 * 1024):.1f} MiB")
    print()
    print(
        "WARNING: this testing APK contains the credentials from core/utils/env.py. "
        "Anyone who obtains the APK can extract them. Do not publish or share it."
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.returncode or 1)
