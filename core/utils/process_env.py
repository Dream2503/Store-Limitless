"""Keep frozen Python libraries out of external host subprocesses."""
from __future__ import annotations

import os
import sys
from collections.abc import Mapping


def host_process_env(environment: Mapping[str, str] | None = None) -> dict[str, str]:
    """Restore the host loader path only in the child's environment.

    PyInstaller needs its own library path for the Python process. Never
    mutate os.environ here: other threads may be importing bundled modules.
    """
    env = dict(os.environ if environment is None else environment)
    if sys.platform.startswith("linux") and getattr(sys, "frozen", False):
        original = env.get("LD_LIBRARY_PATH_ORIG")
        if original is None:
            env.pop("LD_LIBRARY_PATH", None)
        else:
            env["LD_LIBRARY_PATH"] = original
    return env
