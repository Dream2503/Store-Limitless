"""Pydantic model compatibility for the Android embedded runtime.

Desktop uses the repository's current Pydantic v2 release. The Chaquopy Android
build pins Pydantic v1 because it is pure Python and does not require a compiled
pydantic-core extension. Keep the small v2-shaped model API used by StoreLimitless
available on both versions.
"""

from __future__ import annotations

import json
from typing import Any

import pydantic
from pydantic import BaseModel

PYDANTIC_V2 = int(pydantic.VERSION.split(".", 1)[0]) >= 2


class StoreLimitlessModel(BaseModel):
    """Base model with one stable API across supported Pydantic major versions."""

    if PYDANTIC_V2:
        model_config = pydantic.ConfigDict(from_attributes=True)
    else:
        class Config:
            orm_mode = True

        def model_dump(self, *, mode: str = "python", **kwargs: Any) -> dict[str, Any]:
            """Provide Pydantic v2's model_dump interface using Pydantic v1."""
            if mode == "json":
                return json.loads(self.json(**kwargs))
            return self.dict(**kwargs)

        @classmethod
        def model_validate(cls, value: Any, **kwargs: Any) -> StoreLimitlessModel:
            """Provide Pydantic v2's model_validate interface using Pydantic v1."""
            if isinstance(value, dict):
                return cls.parse_obj(value)
            return cls.from_orm(value)
