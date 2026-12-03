"""Non-destructive PostgreSQL recovery archives. Run from repository root.

Requires matching PostgreSQL client utilities (pg_dump, pg_restore, psql).
Source: DATABASE_URL. Restore destination: RESTORE_DATABASE_URL.
No application services, database ID renumbering, or Redis writes are needed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

FORMAT = 1
ARCHIVE = "metadata.dump"
MANIFEST = "manifest.json"
REPO_ROOT = Path(__file__).resolve().parents[2]
CORE_TABLES = ("users", "directories", "files")


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _database_env(name: str) -> dict[str, str]:
    value = os.environ.get(name, "").strip()
    if not value.startswith(("postgresql://", "postgres://")):
        raise ValueError(f"Set {name} to the appropriate PostgreSQL connection URI")
    # Parse using libpq's own URI parser through the existing psycopg dependency.
    # Use PG* variables so credentials never appear in subprocess arguments.
    from psycopg.conninfo import conninfo_to_dict

    try:
        params = conninfo_to_dict(value)
    except Exception:
        raise ValueError(f"Invalid connection URI in {name}") from None
    supported = {
        "host": "PGHOST", "hostaddr": "PGHOSTADDR", "port": "PGPORT",
        "dbname": "PGDATABASE", "user": "PGUSER", "password": "PGPASSWORD",
        "sslmode": "PGSSLMODE", "sslrootcert": "PGSSLROOTCERT",
        "sslcert": "PGSSLCERT", "sslkey": "PGSSLKEY",
        "connect_timeout": "PGCONNECT_TIMEOUT", "options": "PGOPTIONS",
        "target_session_attrs": "PGTARGETSESSIONATTRS", "application_name": "PGAPPNAME",
        "channel_binding": "PGCHANNELBINDING", "sslnegotiation": "PGSSLNEGOTIATION",
    }
    if (set(params) - supported.keys() or not params.get("host") or not params.get("user") or not params.get("dbname")
            or "=" in params["dbname"] or "://" in params["dbname"]):
        raise ValueError("Connection URI requires explicit host, user, database name and supported libpq options")
    environment = {key: val for key, val in os.environ.items()
                   if not key.startswith("PG") and key not in ("DATABASE_URL", "RESTORE_DATABASE_URL")}
    environment.update({supported[key]: str(val) for key, val in params.items()})
    environment.setdefault("PGCONNECT_TIMEOUT", "15")
    return environment


def _run(tool: str, args: list[str], env: dict[str, str] | None = None) -> str:
    executable = shutil.which(tool)
    if not executable:
        raise RuntimeError(f"{tool} is not installed; install compatible PostgreSQL client tools")
    result = subprocess.run(
        [executable, *args], env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        text=True, encoding="utf-8", errors="replace",
    )
    if result.returncode:
        # libpq diagnostics may include connection details. Do not echo them.
        raise RuntimeError(f"{tool} failed (exit {result.returncode}); check connectivity, permissions and client version")
    return result.stdout.strip()


def _sql(environment: dict[str, str], query: str) -> str:
    return _run("psql", ["-X", "--no-password", "--tuples-only", "--no-align",
                         "--set=ON_ERROR_STOP=1", "--command", query], environment)


def _private_destination(path: Path) -> Path:
    target = path.expanduser().resolve()
    if target == REPO_ROOT or REPO_ROOT in target.parents:
        raise ValueError("Choose a private backup directory outside the repository")
    if target.exists():
        raise FileExistsError("Backup destination already exists; choose a new directory")
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def create_archive(destination: Path) -> Path:
    """Write a new checksummed archive without mutating source metadata."""
    environment = _database_env("DATABASE_URL")
    target = _private_destination(destination)
    staging = Path(tempfile.mkdtemp(prefix=".storelimitless-backup-", dir=target.parent))
    try:
        archive = staging / ARCHIVE
        _run("pg_dump", ["--no-password", "--format=custom", "--schema=public",
                         "--exclude-table-data=public.device_sessions",
                         "--exclude-table-data=public.auth_sessions",
                         "--file", str(archive)], environment)
        archive.chmod(0o600)
        if not archive.stat().st_size:
            raise RuntimeError("Empty backup archive")
        _run("pg_restore", ["--list", str(archive)])
        manifest = {"format": FORMAT, "created_at": datetime.now(timezone.utc).isoformat(),
                    "archive": ARCHIVE, "bytes": archive.stat().st_size, "sha256": _digest(archive),
                    "scope": "public schema metadata; session rows excluded; no Discord payload bytes"}
        metadata = staging / MANIFEST
        metadata.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        metadata.chmod(0o600)
        verify_archive(staging)
        # Never replace an existing backup. Publish only a complete archive.
        target.mkdir(mode=0o700)
        try:
            archive.replace(target / ARCHIVE)
            metadata.replace(target / MANIFEST)
        except Exception:
            shutil.rmtree(target, ignore_errors=True)
            raise
        return target
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def verify_archive(directory: Path) -> Path:
    directory = directory.expanduser().resolve()
    metadata = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
    archive = directory / ARCHIVE
    if (metadata.get("format") != FORMAT or metadata.get("archive") != ARCHIVE
            or metadata.get("bytes") != archive.stat().st_size
            or metadata.get("sha256") != _digest(archive)):
        raise ValueError("Backup manifest or archive checksum mismatch")
    listing = _run("pg_restore", ["--list", str(archive)])
    for name in CORE_TABLES:
        if not any(f" TABLE DATA public {name} " in line for line in listing.splitlines()):
            raise ValueError(f"Archive is missing required metadata table: {name}")
    return archive


def restore_archive(directory: Path, *, confirmed: bool) -> dict[str, int]:
    """Restore only to an explicitly selected, fresh database; never drop data."""
    if not confirmed:
        raise ValueError("Specify --confirm-empty-target after preparing a fresh database")
    archive = verify_archive(directory)
    environment = _database_env("RESTORE_DATABASE_URL")
    if os.environ.get("DATABASE_URL", "").strip() and (
            _database_env("DATABASE_URL").get("PGHOST"), _database_env("DATABASE_URL").get("PGPORT", "5432"),
            _database_env("DATABASE_URL").get("PGDATABASE")) == (
                environment.get("PGHOST"), environment.get("PGPORT", "5432"), environment.get("PGDATABASE")):
        raise ValueError("Restore destination must not be the configured source database")
    objects = _sql(environment, """
        SELECT COUNT(*) FROM (
          SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
          WHERE n.nspname = 'public' AND c.relkind IN ('r','p','v','m','S','f')
          UNION ALL
          SELECT p.oid FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
          WHERE n.nspname = 'public'
        ) objects
    """)
    if objects != "0":
        raise ValueError("Restore refused: destination public schema is not empty")
    # No --clean, --create or --disable-triggers. Constraints are restored normally.
    # Use a dedicated, offline destination; do not start the application until complete.
    _run("pg_restore", ["--no-password", "--dbname", environment["PGDATABASE"],
                        "--single-transaction", "--exit-on-error", "--no-owner", "--no-acl",
                        str(archive)], environment)
    counts = {}
    for name in CORE_TABLES:
        counts[name] = int(_sql(environment, f"SELECT COUNT(*) FROM public.{name}"))
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("backup", "verify", "restore"):
        sub = actions.add_parser(action)
        sub.add_argument("directory", type=Path)
        if action == "restore":
            sub.add_argument("--confirm-empty-target", action="store_true")
    args = parser.parse_args()
    try:
        if args.action == "backup":
            target = create_archive(args.directory)
            verify_archive(target)
            print(f"Metadata backup saved and archive verified: {target}")
        elif args.action == "verify":
            verify_archive(args.directory)
            print("Metadata archive checksum and required table entries verified.")
        else:
            counts = restore_archive(args.directory, confirmed=args.confirm_empty_target)
            print("Restored metadata row counts:", json.dumps(counts, sort_keys=True))
            print("Before production use, verify actual file downloads with the restored database.")
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
        print(f"Recovery failed: {type(error).__name__}: {error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
