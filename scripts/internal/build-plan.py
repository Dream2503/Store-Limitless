#!/usr/bin/env python3
"""Dependency-aware build receipts. No parsing of human-readable git pull output."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile

TARGETS = ("desktop-local", "desktop-cloud", "android", "web", "proxy")
DESKTOP = {"desktop-local", "desktop-cloud"}
BACKEND = DESKTOP | {"android"}
FRONTEND = {"desktop-local", "android", "web"}


def affected(path):
    if path == "test.py":
        return set()  # Temporary maintenance utility, not packaged runtime.
    name = path.rsplit("/", 1)[-1]
    if name in {".gitignore", ".gitattributes", "LICENSE", "README.md", "AGENTS.md"} or name.lower().endswith(".md"):
        return set()
    if path.startswith("backend/cloudflare/") or path == "scripts/internal/deploy-cloudflare.py":
        return {"proxy"}
    if path.startswith("android/") or path == "scripts/internal/build-android.sh":
        return {"android"}
    if path == "frontend/vercel.json" or path == "scripts/internal/build-vercel.sh":
        return {"web"}
    if path.startswith("frontend/"):
        return FRONTEND
    if path in {"requirements.txt", "storelimitless-backend.spec", "scripts/internal/build-desktop.sh"}:
        return DESKTOP
    if path.startswith(("backend/", "core/")) or path.endswith(".py") and not path.startswith("scripts/"):
        return BACKEND
    if path in {"build.sh", "scripts/internal/build-plan.py", "scripts/internal/build-supervisor.py"}:
        return set()
    if path.startswith("scripts/"):
        return BACKEND | {"web"}
    if path.endswith((".kt", ".java", ".kts")):
        return {"android"}
    if path.endswith((".js", ".jsx", ".ts", ".tsx", ".css", ".html")):
        return FRONTEND
    return set()


def changed(root, before, after):
    result = subprocess.run(
        ["git", "-C", str(root), "diff", "--no-renames", "--name-only", "-z", before, after, "--"],
        capture_output=True, check=True,
    )
    paths = result.stdout.split(b"\0")
    return set().union(*(affected(os.fsdecode(p)) for p in paths if p))


def receipt_dir(root):
    scope = "\0".join(os.environ.get(k, "") for k in ("VERSION", "GITHUB_REPO", "GITHUB_RELEASE_TAG"))
    return root / "build" / "build-receipts" / hashlib.sha256(scope.encode()).hexdigest()[:20]


def write_receipt(directory, target, commit):
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as file:
        file.write(commit + "\n")
        temp = file.name
    os.replace(temp, directory / target)


def main():
    action, root, commit, *selected = sys.argv[1:]
    root = Path(root)
    directory = receipt_dir(root)
    if action == "init":
        # Migration baseline: do not force a full rebuild merely because this
        # planner is new. Explicit all is available to establish fresh outputs.
        for target in TARGETS:
            if not (directory / target).exists():
                write_receipt(directory, target, commit)
    elif action == "plan":
        cache = {}
        pending = []
        for target in TARGETS:
            if (directory / (target + ".pending")).exists():
                pending.append(target)
                continue
            try:
                before = (directory / target).read_text().strip()
                if before not in cache:
                    cache[before] = changed(root, before, commit)
                if target in cache[before]:
                    pending.append(target)
            except (OSError, subprocess.CalledProcessError):
                pending.append(target)
        print(" ".join(pending))
    elif action in {"pending", "mark"}:
        for target in selected:
            if target not in TARGETS:
                raise ValueError("Unknown target: " + target)
            if action == "pending":
                write_receipt(directory, target + ".pending", commit)
            else:
                write_receipt(directory, target, commit)
                (directory / (target + ".pending")).unlink(missing_ok=True)
    else:
        raise ValueError("Unknown action: " + action)


if __name__ == "__main__":
    main()
