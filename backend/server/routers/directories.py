"""Directory, file lifecycle, search, rename, and move endpoints."""

from __future__ import annotations

from contextlib import aclosing
from datetime import datetime, timezone
from pathlib import Path
from typing import cast
from uuid import uuid4

import aiofiles
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
import pydantic
from pydantic import BaseModel, Field

from backend.database.models import Directory, File, User
from backend.database.redis_server import Redis
from backend.server.jwt_handler import OAuth2_scheme, get_authenticated_cached_user, get_current_user, get_current_username
from backend.server.security import create_public_directory_share_id, create_public_share_id, create_public_stream_token, create_public_zip_token, create_session_bound_stream_token
from backend.server.utils import perform_validation
from core.config import TRANSFER_PATH
from core.storage import Database
from core.transfer import file_upload
from core.ingestion.queue import enqueue_ingestion_upload, ingestion_upload_slot, guard_disk_space, drain_task
from core.utils import write_log

router: APIRouter = APIRouter()

MAX_EDITABLE_TEXT_SIZE = 5_000_000
EDITABLE_TEXT_EXTENSIONS = {
    "txt", "text", "log", "csv", "tsv", "json", "jsonl", "xml", "yaml", "yml", "toml", "ini", "cfg", "conf", "env",
    "html", "htm", "css", "scss", "sass", "js", "jsx", "mjs", "cjs", "ts", "tsx", "py", "pyw", "ipynb",
    "c", "h", "cc", "cpp", "cxx", "hpp", "hh", "hxx", "rs", "go", "java", "kt", "kts", "swift", "rb", "php",
    "sh", "bash", "zsh", "fish", "sql", "r", "lua", "pl", "pm", "ex", "exs", "erl", "hrl", "hs", "lhs",
    "scala", "sc", "dart", "vue", "svelte", "graphql", "gql", "proto", "make", "cmake", "dockerfile",
    "gitignore", "editorconfig", "diff", "patch", "properties", "gradle", "markdown", "mdown", "mkd", "md",
}


def _file_record(file: File) -> dict[str, object]:
    """Serialize file metadata without provider URLs, exposing only the link count."""

    record: dict[str, object] = file.model_dump(mode="json", exclude={"links"})
    record["total_parts"] = file.part_count
    return record


# Pydantic v1 uses max_items for sequence fields; Pydantic v2 uses max_length.
# Keep the same 500-item per-list limit on Android and desktop.
_ZIP_LIST_LIMIT = (
    {"max_length": 500}
    if int(pydantic.VERSION.split(".", 1)[0]) >= 2
    else {"max_items": 500}
)


class ZipDownloadRequest(BaseModel):
    """Active file and folder IDs to combine in a streamed ZIP archive."""

    file_ids: list[int] = Field(default_factory=list, **_ZIP_LIST_LIMIT)
    folder_ids: list[int] = Field(default_factory=list, **_ZIP_LIST_LIMIT)


@router.post("/files/zip-link")
async def create_zip_download_link(
        payload: ZipDownloadRequest,
        user: User = Depends(get_current_user),
        session_token: str = Depends(OAuth2_scheme),
) -> dict[str, object]:
    """Validate the selected files and create a short-lived streaming ZIP URL."""

    file_ids = payload.file_ids
    folder_ids = payload.folder_ids
    selected_count = len(file_ids) + len(folder_ids)

    if selected_count < 1 or selected_count > 500 or (not folder_ids and len(file_ids) < 2):
        raise HTTPException(
            status_code=422,
            detail="Select one folder or at least two files, with no more than 500 selected items",
        )
    if any(file_id <= 0 for file_id in file_ids):
        raise HTTPException(status_code=422, detail="File IDs must be positive integers")
    if any(folder_id <= 0 for folder_id in folder_ids):
        raise HTTPException(status_code=422, detail="Folder IDs must be positive integers")
    if len(set(file_ids)) != len(file_ids) or len(set(folder_ids)) != len(folder_ids):
        raise HTTPException(status_code=422, detail="Duplicate selected IDs are not allowed")

    # Resolve ownership and active/trash state before minting a public download token.
    for file_id in file_ids:
        file = await File.get(user.username, fid=file_id)
        if file is None or file.username != user.username:
            raise HTTPException(status_code=404, detail=f"Active file {file_id} was not found")

    for folder_id in folder_ids:
        folder = await Directory.get(user.username, did=folder_id)
        if folder is None or folder.username != user.username:
            raise HTTPException(status_code=404, detail=f"Active folder {folder_id} was not found")

    write_log("INFO", Database, "ZIP LINK", user.username, f"Created ZIP link file_count={len(file_ids)} folder_count={len(folder_ids)}")
    return {
        "public_token": create_public_zip_token(
            file_ids,
            user.username,
            folder_ids=folder_ids,
            expires_in=6 * 60 * 60,
            session_token=session_token,
        ),
        "expires_in": 6 * 60 * 60,
    }


@router.post("/create-folder")
async def create_folder(directory: str, name: str, user: User = Depends(get_current_user)) -> JSONResponse:
    """Create a directory within the authenticated user’s filesystem."""

    folder: Directory = Directory(
        path=Path(perform_validation(directory, "directory")) / perform_validation(name, "file_name"),
        modified_at=datetime.now(timezone.utc),
        username=user.username,
    )
    await folder.save()
    write_log("INFO", Database, "FILESYSTEM", user.username, f"Created directory id={folder.id} path={folder.path}")
    return JSONResponse({
        "message": "Folder created successfully",
        "directory": str(folder),
    })


@router.get("/search")
async def search(
        query: str = Query(..., min_length=1, description="File or directory name to search for"),
        user: User = Depends(get_current_user),
        trash: bool = Query(False, description="Search trashed files and directories"),
) -> dict[str, list[dict[str, object]]]:
    """Search this user's files and directories by name across all folders."""

    query = query.strip()

    if not query:
        raise HTTPException(status_code=422, detail="Search query cannot be empty")

    matching_files: list[File] = await File.get_all(user.username, trash=trash, file_name=query)
    matching_directories: list[Directory] = await Directory.get_all(user.username, trash=trash, directory_name=query, )
    files: list[dict[str, object]] = []

    for file in matching_files:
        directory: Directory | None = await Directory.get(user.username, did=file.directory_id, trash=trash)
        item = _file_record(file)
        item["directory"] = str(directory.path) if directory is not None else ""
        files.append(item)

    directories: list[dict[str, object]] = [directory.model_dump(mode="json") for directory in matching_directories]
    return {"files": files, "directories": directories}


@router.get("/directory")
async def get_directory(directory: str, user: User = Depends(get_current_user)) -> JSONResponse:
    """Return the child directories and files at a requested path."""

    directory_obj: Directory | None = await Directory.get(user.username, path=Path(directory))

    if directory_obj is None:
        raise HTTPException(status_code=404, detail="Directory not found")

    directories = await Directory.get_all(user.username, directory=Path(directory))
    files = await File.get_all(user.username, directory_id=directory_obj.id)
    return JSONResponse([
        [item.model_dump(mode="json") for item in directories],
        [_file_record(file) for file in files],
    ])


@router.get("/trash")
async def get_trash(user: User = Depends(get_current_user)) -> JSONResponse:
    """Return cached trashed directories and files without performing a database purge."""

    directories = await Directory.get_all(user.username, trash=True)
    files = await File.get_all(user.username, trash=True)
    return JSONResponse([
        [item.model_dump(mode="json") for item in directories],
        [_file_record(file) for file in files],
    ])


@router.get("/tree")
async def get_file_tree(
        refresh: bool = Query(False, description="Explicitly rebuild this user's metadata cache from PostgreSQL"),
        username: str = Depends(get_current_username),
) -> JSONResponse:
    """Return the authenticated user's complete file tree from Redis/SQLite.

    Ordinary tree reads use the cache. A valid durable session can recover a
    missing cache after restart; explicit refresh rebuilds it on demand. The same Redis facade uses SQLiteRedisClient on Android.
    """

    if refresh:
        refreshed_user = await User.get_from_database(username)
        if refreshed_user is None:
            raise HTTPException(status_code=404, detail="User not found while refreshing account metadata")
        user = refreshed_user
        await Redis.set(f"user:{username}", user)
        # Expired trash is removed only during an explicit metadata refresh or login.
        await File.purge_expired(username)
    else:
        user = await get_authenticated_cached_user(username)

    directory_records, file_records = await Redis.get_tree_records(user.username)
    directory_path_by_id = {
        int(directory["id"]): str(directory["path"])
        for directory in directory_records
        if directory.get("id") is not None
    }
    for file in file_records:
        file["directory"] = directory_path_by_id.get(int(file.get("directory_id") or 0), "")

    storage_used_bytes = sum(max(0, int(file.get("size") or 0)) for file in file_records)
    return JSONResponse(
        {
            "directories": directory_records,
            "files": file_records,
            "storage_used_bytes": storage_used_bytes,
        },
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


def _clean_name(name: str, entity: str) -> str:
    """Validate a single file/folder name shared by rename operations."""

    clean_name: str = perform_validation(name.strip(), "file_name")

    if not clean_name or clean_name in {".", ".."} or "/" in clean_name or "\\" in clean_name:
        raise HTTPException(status_code=422, detail=f"Invalid {entity} name")

    return clean_name


async def _update_file_fields(file: File, *, name: str | None = None, directory_id: int | None = None) -> None:
    """Persist supported file changes for both rename and move operations."""

    if name is not None:
        file.name = name

    if directory_id is not None:
        file.directory_id = directory_id

    await file.update(include_links=False)


async def _rewrite_directory_tree_path(user: User, directory: Directory, new_path: Path) -> None:
    """Update a directory path and its descendant paths after rename or move."""

    old_path: Path = Path(directory.path)

    if old_path == new_path:
        return

    all_directories: list[Directory] = await Directory.get_all(user.username)
    descendants: list[tuple[Directory, Path]] = []

    for candidate in all_directories:
        if candidate.id == directory.id or candidate.username != user.username:
            continue

        try:
            relative_path: Path = Path(candidate.path).relative_to(old_path)

        except ValueError:
            continue

        if relative_path != Path("."):
            descendants.append((candidate, relative_path))

    directory.path = new_path
    await directory.update()

    for child, relative_path in sorted(descendants, key=lambda entry: len(entry[1].parts), reverse=True):
        child.path = new_path / relative_path
        await child.update()


@router.patch("/file/{fid}/rename")
async def rename_file(fid: int, name: str = Query(..., min_length=1, max_length=255), user: User = Depends(get_current_user)) -> JSONResponse:
    """Rename a file owned by the authenticated user."""

    file: File | None = await File.get(user.username, fid=fid, load_links=False)

    if file is None or file.username != user.username:
        raise HTTPException(status_code=404, detail="File not found")

    clean_name: str = _clean_name(name, "file")

    if clean_name != file.name:
        same_directory_files: list[File] = await File.get_all(user.username, directory_id=file.directory_id)

        if any(candidate.id != file.id and candidate.name == clean_name for candidate in same_directory_files):
            raise HTTPException(status_code=409, detail="A file with that name already exists in this directory")

        old_name: str = file.name
        await _update_file_fields(file, name=clean_name)
        write_log("INFO", Database, "FILESYSTEM", user.username, f"Renamed file id={fid} old_name={old_name!r} new_name={clean_name!r}")

    return JSONResponse({"message": "File renamed successfully", "id": fid, "name": file.name})


@router.patch("/directory/{did}/rename")
async def rename_directory(did: int, name: str = Query(..., min_length=1, max_length=255), user: User = Depends(get_current_user), ) -> JSONResponse:
    """Rename a directory using the shared path-rewrite helper."""

    directory: Directory | None = await Directory.get(user.username, did=did)

    if directory is None or directory.username != user.username:
        raise HTTPException(status_code=404, detail="Directory not found")

    old_path: Path = Path(directory.path)

    if old_path == Path("/home"):
        raise HTTPException(status_code=400, detail="The home directory cannot be renamed")

    clean_name: str = _clean_name(name, "directory")
    new_path: Path = old_path.with_name(clean_name)

    if new_path == old_path:
        return JSONResponse({
            "message": "Directory name unchanged",
            "id": did,
            "name": clean_name,
            "path": str(old_path),
        })

    existing: Directory | None = await Directory.get(user.username, path=new_path)

    if existing is not None and existing.id != did:
        raise HTTPException(status_code=409, detail="A folder with that name already exists")

    await _rewrite_directory_tree_path(user, directory, new_path)
    write_log("INFO", Database, "FILESYSTEM", user.username, f"Renamed directory id={did} old_path={old_path} new_path={new_path}")
    return JSONResponse({
        "message": "Directory renamed successfully",
        "id": did,
        "name": clean_name,
        "path": str(new_path),
    })


async def _resolve_move_destination(user: User, directory_path: str) -> Directory:
    """Find an existing destination directory owned by the authenticated user."""

    destination: Directory | None = await Directory.get(user.username, path=Path(directory_path))

    if destination is None or destination.username != user.username:
        raise HTTPException(status_code=404, detail="Destination directory not found")

    return destination


async def _move_file_to_directory(user: User, fid: int, destination: Directory) -> dict[str, object]:
    """Move one owned file to a destination, shared by single and bulk routes."""

    file: File | None = await File.get(user.username, fid=fid, load_links=False)

    if file is None or file.username != user.username:
        raise HTTPException(status_code=404, detail="File not found")

    if file.directory_id == destination.id:
        return {
            "status": "unchanged", "type": "file", "id": fid, "name": file.name,
            "message": "File is already in that directory", "directory": str(destination.path),
        }

    destination_files: list[File] = await File.get_all(user.username, directory_id=destination.id)
    reserved_names = {
        candidate.name
        for candidate in destination_files
        if candidate.id != file.id
    }

    # File records have stable IDs, so equal filenames from different source
    # folders can coexist in search and in a multi-select drag. When they land
    # in the same destination, preserve every file by applying the same
    # numbered-suffix convention used by File.save().
    final_name = file.name
    if final_name in reserved_names:
        original_path = Path(file.name)
        stem, extension = original_path.stem, original_path.suffix
        suffix = 1
        final_name = f"{stem}({suffix}){extension}"
        while final_name in reserved_names:
            suffix += 1
            final_name = f"{stem}({suffix}){extension}"

    await _update_file_fields(file, name=final_name, directory_id=destination.id)
    return {
        "status": "moved", "type": "file", "id": fid, "name": file.name,
        "message": "File moved successfully", "directory_id": destination.id,
        "directory": str(destination.path),
    }


async def _move_directory_to_destination(user: User, did: int, destination: Directory) -> dict[str, object]:
    """Move one owned directory, preserving descendant paths."""
    source: Directory | None = await Directory.get(user.username, did=did)

    if source is None or source.username != user.username:
        raise HTTPException(status_code=404, detail="Directory not found")

    old_path: Path = Path(source.path)

    if old_path == Path("/home"):
        raise HTTPException(status_code=400, detail="The home directory cannot be moved")

    destination_path: Path = Path(destination.path)

    try:
        destination_path.relative_to(old_path)

    except ValueError:
        pass

    else:
        raise HTTPException(status_code=400, detail="A folder cannot be moved into itself or one of its descendants")

    new_path: Path = destination_path / old_path.name

    if new_path == old_path:
        return {
            "status": "unchanged", "type": "folder", "id": did, "name": old_path.name,
            "message": "Directory is already in that location", "path": str(old_path),
        }

    existing: Directory | None = await Directory.get(user.username, path=new_path)

    if existing is not None and existing.id != did:
        raise HTTPException(status_code=409, detail=f'A folder named "{new_path.name}" already exists in the destination')

    await _rewrite_directory_tree_path(user, source, new_path)
    return {
        "status": "moved", "type": "folder", "id": did, "name": new_path.name,
        "message": "Directory moved successfully", "path": str(new_path),
    }


@router.patch("/file/{fid}/move")
async def move_file(fid: int, directory: str = Query(..., min_length=1), user: User = Depends(get_current_user)) -> JSONResponse:
    """Move a file to an existing destination directory."""

    destination: Directory = await _resolve_move_destination(user, directory)
    result: dict[str, object] = await _move_file_to_directory(user, fid, destination)
    write_log("INFO", Database, "FILESYSTEM", user.username, f"Moved file id={fid} destination={destination.path} status={result.get('status', 'moved')}")
    return JSONResponse(result)


@router.patch("/directory/{did}/move")
async def move_directory(did: int, directory: str = Query(..., min_length=1), user: User = Depends(get_current_user)) -> JSONResponse:
    """Move a directory and preserve the paths of its descendants."""

    destination: Directory = await _resolve_move_destination(user, directory)
    result: dict[str, object] = await _move_directory_to_destination(user, did, destination)
    write_log("INFO", Database, "FILESYSTEM", user.username, f"Moved directory id={did} destination={destination.path} status={result.get('status', 'moved')}")
    return JSONResponse(result)


@router.patch("/move")
async def move_items(directory: str = Body(...), items: list[dict[str, object]] = Body(...), user: User = Depends(get_current_user)) -> JSONResponse:
    """Move files and folders using decomposed request-body arguments."""

    if not items:
        raise HTTPException(status_code=422, detail="Select at least one file or folder to move")

    validated_items: list[tuple[str, int]] = []

    for item in items:
        item_type: object = item.get("type")
        item_id: object = item.get("id")

        if not isinstance(item_type, str) or item_type not in {"file", "folder"}:
            raise HTTPException(status_code=422, detail="Each item must have type 'file' or 'folder'")

        if isinstance(item_id, bool) or not isinstance(item_id, (int, str)):
            raise HTTPException(status_code=422, detail="Each item must have an integer id")

        try:
            parsed_id: int = int(item_id)

        except ValueError as error:
            raise HTTPException(status_code=422, detail="Each item must have an integer id") from error

        validated_items.append((item_type, parsed_id))

    destination: Directory = await _resolve_move_destination(user, directory)
    moved: list[dict[str, object]] = []
    unchanged: list[dict[str, object]] = []
    failed: list[dict[str, object]] = []
    seen: set[tuple[str, int]] = set()

    for item_type, item_id in validated_items:
        identity: tuple[str, int] = (cast("str", item_type), cast("int", item_id))

        if identity in seen:
            continue

        seen.add(identity)

        try:
            result: dict[str, object] = await (
                _move_file_to_directory(user, cast("int", item_id), destination)
                if item_type == "file"
                else _move_directory_to_destination(user, cast("int", item_id), destination)
            )

            if result.get("status") == "unchanged":
                unchanged.append(result)

            else:
                moved.append(result)

        except HTTPException as error:
            failed.append({
                "type": item_type,
                "id": item_id,
                "error": error.detail,
                "status_code": error.status_code,
            })

    write_log(
        "INFO" if not failed else "WARNING",
        Database,
        "FILESYSTEM",
        user.username,
        f"Bulk move destination={destination.path} requested={len(validated_items)} moved={len(moved)} "
        f"unchanged={len(unchanged)} failed={len(failed)}",
    )
    return JSONResponse({
        "message": "Bulk move completed",
        "destination": str(destination.path),
        "moved": moved,
        "unchanged": unchanged,
        "failed": failed,
    })


@router.delete("/file/{fid}")
async def file_delete(fid: int, user: User = Depends(get_current_user)) -> JSONResponse:
    """Move an owned file to the user’s trash."""

    file: File | None = await File.get(user.username, fid=fid, load_links=False)

    if file is None:
        raise HTTPException(status_code=404, detail="File not found")

    if file.username != user.username:
        raise HTTPException(status_code=403, detail="Access denied")

    await file.move_to_trash()
    write_log("INFO", Database, "FILESYSTEM", user.username, f"Moved file to trash id={fid} name={file.name!r}")
    return JSONResponse({"message": "File moved to trash"})


@router.delete("/directory/{did}")
async def directory_delete(did: int, user: User = Depends(get_current_user)) -> JSONResponse:
    """Move an owned directory to the user’s trash."""

    directory: Directory | None = await Directory.get(user.username, did=did)

    if directory is None:
        raise HTTPException(status_code=404, detail="Directory not found")

    if directory.username != user.username:
        raise HTTPException(status_code=403, detail="Access denied")

    await directory.move_to_trash()
    write_log("INFO", Database, "FILESYSTEM", user.username, f"Moved directory to trash id={did} path={directory.path}")
    return JSONResponse({"message": "Directory moved to trash"})


@router.delete("/trash/file/{fid}")
async def permanently_delete(fid: int, user: User = Depends(get_current_user)) -> JSONResponse:
    """Permanently delete a file already in the user’s trash."""

    file: File | None = await File.get(user.username, fid=fid, trash=True, load_links=False)

    if file is None or file.username != user.username:
        raise HTTPException(status_code=404, detail="File not found")

    await file.delete()
    write_log("INFO", Database, "FILESYSTEM", user.username, f"Permanently deleted file id={fid} name={file.name!r} bytes={file.size}")
    return JSONResponse({"message": "Permanently deleted"})


async def _permanently_delete_directory_tree(user: User, directory: Directory) -> None:
    """Permanently delete all files and subdirectories regardless of their individual trash state."""

    if directory.id is None:
        raise ValueError("Directory has no ID")

    files: list[File] = [
        *await File.get_all(user.username, directory_id=directory.id),
        *await File.get_all(user.username, directory_id=directory.id, trash=True),
    ]

    for file in files:
        await file.delete()

    active_children: list[Directory] = await Directory.get_all(user.username, directory=directory.path)
    trashed_children: list[Directory] = await Directory.get_all(user.username, directory=directory.path, trash=True)
    children_by_id: dict[int, Directory] = {child.id: child for child in (*active_children, *trashed_children) if child.id is not None}

    for child in children_by_id.values():
        await _permanently_delete_directory_tree(user, child)

    await directory.delete()


@router.delete("/trash/directory/{did}")
async def permanently_delete_directory(did: int, user: User = Depends(get_current_user)) -> JSONResponse:
    """Delete a trashed directory and recursively delete its contents."""

    directory: Directory | None = await Directory.get(user.username, did=did, trash=True)

    if directory is None or directory.username != user.username:
        raise HTTPException(status_code=404, detail="Directory not found")

    await _permanently_delete_directory_tree(user, directory)
    write_log("INFO", Database, "FILESYSTEM", user.username, f"Permanently deleted directory tree id={did} path={directory.path}")
    return JSONResponse({"message": "Permanently deleted"})


@router.post("/trash/file/{fid}/restore")
async def restore_file(fid: int, user: User = Depends(get_current_user)) -> JSONResponse:
    """Restore a file from the user’s trash."""

    file: File | None = await File.get(user.username, fid=fid, trash=True, load_links=False)

    if file is None or file.username != user.username:
        raise HTTPException(status_code=404, detail="File not found")

    await file.restore()
    write_log("INFO", Database, "FILESYSTEM", user.username, f"Restored file id={fid} name={file.name!r}")
    return JSONResponse({"message": "Restored"})


@router.post("/trash/directory/{did}/restore")
async def restore_directory(did: int, user: User = Depends(get_current_user)) -> JSONResponse:
    """Restore a directory from the user’s trash."""

    directory: Directory | None = await Directory.get(user.username, did=did, trash=True)

    if directory is None or directory.username != user.username:
        raise HTTPException(status_code=404, detail="Directory not found")

    await directory.restore()
    write_log("INFO", Database, "FILESYSTEM", user.username, f"Restored directory id={did} path={directory.path}")
    return JSONResponse({"message": "Restored"})


@router.get("/file/{fid}/metadata")
async def get_file_metadata(fid: int, user: User = Depends(get_current_user)) -> dict[str, object]:
    """Return minimal metadata for an owned file opened directly by its ID."""

    file: File | None = await File.get(user.username, fid=fid, load_links=False)

    if file is None:
        raise HTTPException(status_code=404, detail="File not found")

    if file.username != user.username:
        raise HTTPException(status_code=403, detail="Access denied")

    return {
        "id": fid,
        "name": file.name,
        "type": file.type,
        "size": max(0, int(file.size or 0)),
        "description": file.description,
    }



@router.put("/file/{fid}/content")
async def replace_text_file_content(
        fid: int,
        request: Request,
        user: User = Depends(get_current_user),
) -> JSONResponse:
    """Upload edited text as fresh provider chunks and replace the existing file record's links."""

    file: File | None = await File.get(user.username, fid=fid)
    if file is None or file.username != user.username:
        raise HTTPException(status_code=404, detail="File not found")

    filename = Path(file.name).name
    extension = filename.rsplit(".", 1)[-1].casefold()
    if extension not in EDITABLE_TEXT_EXTENSIONS:
        raise HTTPException(status_code=415, detail="Editing is supported only for text and source-code files")

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            declared_size = int(content_length)
        except ValueError as error:
            raise HTTPException(status_code=400, detail="Invalid Content-Length header") from error
        if declared_size < 0:
            raise HTTPException(status_code=400, detail="Invalid Content-Length header")
        if declared_size > MAX_EDITABLE_TEXT_SIZE:
            raise HTTPException(status_code=413, detail="Edited text files are limited to 5 MB")

    file_path = TRANSFER_PATH / user.username / "text-edits" / uuid4().hex / filename
    ticket = await enqueue_ingestion_upload(filename, user.username,
                                            size=MAX_EDITABLE_TEXT_SIZE, root=file_path.parent)
    async with ingestion_upload_slot(ticket):
        file_path.parent.mkdir(parents=True, exist_ok=True)
        total_size = 0
        previous_links = list(file.links)
        previous_size = file.size
        previous_description = file.description
        previous_modified_at = file.modified_at

        try:
            async with aiofiles.open(file_path, "wb") as output:
                async for chunk in request.stream():
                    total_size += len(chunk)
                    if total_size > MAX_EDITABLE_TEXT_SIZE:
                        raise HTTPException(status_code=413, detail="Edited text files are limited to 5 MB")
                    guard_disk_space(len(chunk))
                    await output.write(chunk)

            # Upload brand-new storage chunks but keep this file's database identity.
            # The old links remain in PostgreSQL until every new chunk is uploaded.
            file.links = []
            async with aclosing(file_upload(
                    file,
                    file_path,
                    intermediate=True,
                    queue_slot_held=True,
            )) as upload_stream:
                async for _ in upload_stream:
                    pass

            file.modified_at = datetime.now(timezone.utc)
            await file.update()
            write_log(
                "INFO",
                Database,
                "EDIT FILE",
                user.username,
                f"Saved edited file id={fid} name={file.name!r} size={file.size} chunks={len(file.links)}",
            )
            return JSONResponse({
                "id": fid,
                "name": file.name,
                "size": file.size,
                "description": file.description,
                "chunks": len(file.links),
                "modified_at": file.modified_at.isoformat(),
            })

        except HTTPException:
            file.links = previous_links
            file.size = previous_size
            file.description = previous_description
            file.modified_at = previous_modified_at
            raise
        except Exception as error:
            file.links = previous_links
            file.size = previous_size
            file.description = previous_description
            file.modified_at = previous_modified_at
            write_log("ERROR", Database, "EDIT FILE", user.username, f"Failed to save edited file id={fid}: {error}")
            raise HTTPException(status_code=502, detail="The edited file could not be uploaded to storage") from error
        finally:
            file_path.unlink(missing_ok=True)
            try:
                file_path.parent.rmdir()
            except OSError:
                pass


@router.post("/file/{fid}/public-link")
async def create_public_link(fid: int, user: User = Depends(get_current_user)) -> dict[str, str]:
    """Create or reuse a short public share ID for an owned file."""

    file: File | None = await File.get(user.username, fid=fid, load_links=False)

    if file is None:
        raise HTTPException(status_code=404, detail="File not found")

    if file.username != user.username:
        raise HTTPException(status_code=403, detail="Access denied")

    share_id = create_public_share_id(file, user.username)
    legacy_public_token = create_public_stream_token(file=file, username=file.username)

    write_log(
        "INFO",
        Database,
        "PUBLIC LINK",
        user.username,
        f"Created public share link file_id={fid} share_id={share_id} name={file.name!r}",
    )
    # Keep public_token during the transition so older deployed frontends continue
    # to work. New clients should use the opaque share_id and /s/{share_id} route.
    return {"share_id": share_id, "public_token": legacy_public_token}

@router.post("/directory/{did}/public-link")
async def create_public_directory_link(did: int, user: User = Depends(get_current_user)) -> dict[str, str]:
    """Create or reuse a permanent public share ID for an owned active directory."""

    directory: Directory | None = await Directory.get(user.username, did=did)

    if directory is None or directory.username != user.username:
        raise HTTPException(status_code=404, detail="Folder not found")

    share_id = create_public_directory_share_id(directory, user.username)
    write_log(
        "INFO",
        Database,
        "PUBLIC LINK",
        user.username,
        f"Created public folder share link directory_id={did} share_id={share_id} path={directory.path}",
    )
    return {"share_id": share_id}


@router.post("/file/{fid}/private-stream-link")
async def create_private_stream_link(
        fid: int,
        user: User = Depends(get_current_user),
        session_token: str = Depends(OAuth2_scheme),
) -> dict[str, object]:
    """Create a stream URL bound to the current login session, not a public share."""

    file: File | None = await File.get(user.username, fid=fid, load_links=False)
    if file is None or file.username != user.username:
        raise HTTPException(status_code=404, detail="File not found")

    return {
        "public_token": create_session_bound_stream_token(
            file, user.username, session_token, token_type="private-stream",
        ),
        "expires_in": 86400,
    }


@router.post("/file/{fid}/download-link")
async def create_private_download_link(
        fid: int,
        user: User = Depends(get_current_user),
        session_token: str = Depends(OAuth2_scheme),
) -> dict[str, object]:
    """Create a download URL that is revoked when the issuing login session ends."""

    file: File | None = await File.get(user.username, fid=fid, load_links=False)
    if file is None or file.username != user.username:
        raise HTTPException(status_code=404, detail="File not found")

    return {
        "public_token": create_session_bound_stream_token(
            file, user.username, session_token, token_type="private-download",
        ),
        "expires_in": 86400,
    }
