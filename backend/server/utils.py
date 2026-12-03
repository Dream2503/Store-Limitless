"""Input validation helpers shared by the StoreLimitless API."""

from typing import Literal, TypeAlias
from urllib.parse import ParseResult, urlparse

from fastapi import HTTPException


ValueType: TypeAlias = Literal["directory", "file_name", "link"]


def perform_validation(value: str, value_type: ValueType) -> str:
    """Normalize and validate a supported API input value."""

    value = value.strip()

    match value_type:
        case "directory":
            value = "/" + value.strip("/") if value.strip("/") else "/"
            parts: list[str] = value.split("/")[1:]

            if any(not part or part in {".", ".."} or "\\" in part for part in parts):
                raise HTTPException(status_code=400, detail="Invalid directory")

        case "file_name":
            if not value or value in {".", ".."} or "/" in value or "\\" in value:
                raise HTTPException(status_code=400, detail="Invalid file name")

        case "link":
            parsed: ParseResult = urlparse(value)

            if (not value or parsed.scheme not in {"http", "https"} or not parsed.hostname
                    or parsed.username is not None or parsed.password is not None):
                raise HTTPException(status_code=400, detail="Invalid link")

    return value
