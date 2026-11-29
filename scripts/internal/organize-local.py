"""Relocate known legacy local build paths without overwriting user data."""
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "build"


def exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def tracked(path: Path) -> bool:
    result = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "--", path.relative_to(ROOT).as_posix()],
        check=True, capture_output=True, text=True,
    )
    return bool(result.stdout.strip())


def main() -> None:
    BUILD.mkdir(exist_ok=True)
    archive = None

    def relocate(source: Path, destination: Path | None = None) -> None:
        nonlocal archive
        if not exists(source):
            return
        if tracked(source):
            print(f"Skipped tracked source: {source.relative_to(ROOT)}")
            return
        if destination is None or exists(destination):
            if archive is None:
                archive = Path(tempfile.mkdtemp(prefix="legacy-", dir=BUILD))
            destination = archive / source.relative_to(ROOT)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(destination))
        print(f"Moved {source.relative_to(ROOT)} -> {destination.relative_to(ROOT)}")

    old_android = ROOT / ".android-build"
    new_android = BUILD / "android"
    # Do not hide the old version counter if both workspaces exist.
    if exists(old_android) and exists(new_android):
        raise SystemExit("Both .android-build and build/android exist. Preserve both and reconcile Android version state before moving.")
    relocate(old_android, new_android)
    relocate(ROOT / "releases", BUILD / "releases")
    for name in ("build.log", "build-desktop.log"):
        relocate(ROOT / name, BUILD / "logs" / name)
    # Backups can contain a genuine project link. Delete only empty directories.
    for backup in sorted(ROOT.glob(".vercel-context-backup.*")):
        if backup.is_dir() and not backup.is_symlink() and not any(backup.iterdir()) and not tracked(backup):
            backup.rmdir()
            print(f"Removed empty backup: {backup.name}")
        else:
            relocate(backup)
    for backup in sorted(ROOT.glob(".vercelignore.backup.*")):
        relocate(backup)
    # Old Gradle Sync put web output beside tracked licenses.
    assets = ROOT / "android" / "app" / "src" / "main" / "assets"
    for name in ("assets", "config.js", "index.html", "vite.svg"):
        relocate(assets / name)
    relocate(ROOT / "android" / "pyaes")
    print("Local layout organized. Credentials, runtime data, SDK and tracked source retained.")


if __name__ == "__main__":
    main()
