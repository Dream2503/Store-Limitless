"""Define filesystem locations, supported providers, and process-wide logging configuration."""

from __future__ import annotations

import os
import platform
import sys
from logging import INFO, WARNING, basicConfig, getLogger
from threading import RLock
from pathlib import Path
from typing import Literal, TextIO

from filelock import FileLock

HOST: Literal["LOCAL", "CLOUD"] = "LOCAL"
IS_ANDROID: bool = os.environ.get("STORELIMITLESS_PLATFORM", "").strip().lower() == "android"
FROZEN: bool = bool(getattr(sys, "frozen", False))

if IS_ANDROID:
    configured_data_dir = os.environ.get("STORELIMITLESS_DATA_DIR", "").strip()
    if not configured_data_dir:
        raise RuntimeError("STORELIMITLESS_DATA_DIR must be set by the Android application.")
    BASE_DIR: Path = Path(configured_data_dir).expanduser().resolve()
    BASE_DIR.mkdir(parents=True, exist_ok=True)

elif FROZEN:
    if platform.system() == "Windows":
        BASE_DIR: Path = Path(os.getenv("LOCALAPPDATA", str(Path.home() / "AppData/Local"))) / "StoreLimitless"

    else:
        BASE_DIR = Path(os.getenv("XDG_DATA_HOME", str(Path.home() / ".local/share"))) / "storeLimitless"

    BASE_DIR.mkdir(parents=True, exist_ok=True)

else:
    BASE_DIR = Path(__file__).resolve().parent.parent / "data"

TRANSFER_PATH: Path = BASE_DIR / "transfer"
TRANSFER_PATH.mkdir(parents=True, exist_ok=True)

BACKUP_DIR: Path = (
    TRANSFER_PATH / "backup"
    if IS_ANDROID
    else BASE_DIR.parent / "backend" / "database" / "backup"
)
if not IS_ANDROID:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)

RESOURCE_DIR: Path = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
FRONTEND_DIST: Path = RESOURCE_DIR / "frontend" / "dist"

# Android writes logs to its app-owned shared media directory
# (Phone storage/Android/media/<applicationId>/logs) so users can retrieve them
# with the device file manager. Other platforms retain the normal data path.
LOG_DIR: Path = Path(
    os.environ.get("STORELIMITLESS_LOG_DIR", str(BASE_DIR))
).expanduser().resolve()
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_PATH: Path = LOG_DIR / "logs.log"
LOG_LOCK_PATH: Path = LOG_DIR / "logs.lock"
TELEGRAM_SESSION: Path = BASE_DIR / "telegram_bot"

AVAILABLE_DATACENTERS: frozenset[str] = frozenset({"Discord", "Telegram"})

LOG_HANDLER: TextIO = open(LOG_PATH, "a", encoding="utf-8")
# Android runs the embedded backend in one application process. A thread lock
# is sufficient there and avoids POSIX flock(), which Android shared storage
# does not implement. Desktop keeps the inter-process FileLock.
LOCK = RLock() if IS_ANDROID else FileLock(LOG_LOCK_PATH)

basicConfig(level=INFO, filename=LOG_PATH, filemode="a", format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s")
getLogger("httpx").setLevel(WARNING)
getLogger("telethon").setLevel(WARNING)
getLogger("discord.client").setLevel(WARNING)
getLogger("discord.gateway").setLevel(WARNING)
