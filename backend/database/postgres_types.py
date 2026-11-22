"""Small JSONB wrapper shared by psycopg and the Android pg8000 adapter."""

from __future__ import annotations

import os
from typing import Any


if os.environ.get("STORELIMITLESS_PLATFORM", "").strip().lower() == "android":
    class Jsonb:
        """Represent a JSONB value for the Android pg8000 connection adapter."""

        def __init__(self, obj: Any) -> None:
            self.obj = obj
else:
    from psycopg.types.json import Jsonb as Jsonb
