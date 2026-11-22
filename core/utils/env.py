"""Runtime configuration values.

Desktop LOCAL builds keep their private literal assignments in this file.
Android APK builds extract those values at build time into mobile-env.json; the
Android process then exposes them through os.environ.
"""

from __future__ import annotations

import os


IS_ANDROID = os.environ.get("STORELIMITLESS_PLATFORM", "").strip().lower() == "android"

if IS_ANDROID:
    DATABASE_URL: str = os.environ.get("DATABASE_URL", "").strip()
    SECRET_KEY: str = os.environ.get("SECRET_KEY", "").strip()
    GOOGLE_API_KEY: str = os.environ.get("GOOGLE_API_KEY", "").strip()

    DISCORD_TOKEN: str = os.environ.get("DISCORD_TOKEN", "").strip()
    DISCORD_FILE_DUMP_ID: int = int(os.environ.get("DISCORD_FILE_DUMP_ID", "0") or 0)

    TELEGRAM_API_ID: int = int(os.environ.get("TELEGRAM_API_ID", "0") or 0)
    TELEGRAM_API_HASH: str = os.environ.get("TELEGRAM_API_HASH", "").strip()
    TELEGRAM_TOKEN: str = os.environ.get("TELEGRAM_TOKEN", "").strip()
    TELEGRAM_FILE_DUMP_ID: int = int(os.environ.get("TELEGRAM_FILE_DUMP_ID", "0") or 0)

    STORELIMITLESS_PROXY_TOKEN: str
    TELEGRAM_USER_SESSION_STRING: str = os.environ.get("STORELIMITLESS_PROXY_TOKEN", "").strip()
    TELEGRAM_USER_SESSION_STRING: str = os.environ.get("TELEGRAM_USER_SESSION_STRING", "").strip()

else:
    # Values in the desktop installation's private env.py are intentionally
    # not replaced by environment placeholders. This keeps Windows/Linux
    # configuration unchanged while allowing the public source tree to omit
    # private credentials.
    DATABASE_URL: str
    SECRET_KEY: str
    GOOGLE_API_KEY: str

    DISCORD_TOKEN: str
    DISCORD_FILE_DUMP_ID: int

    TELEGRAM_API_ID: int
    TELEGRAM_API_HASH: str
    TELEGRAM_TOKEN: str
    TELEGRAM_FILE_DUMP_ID: int

    STORELIMITLESS_PROXY_TOKEN: str
