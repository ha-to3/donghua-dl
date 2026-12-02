"""How the lite build starts a worker: it runs ITSELF - `<donghua-dl-cli> worker <worker args...>`.

A separate process per call gives stdout streaming per download, kill-to-cancel, and parallel downloads that do not
share stdout. Frozen: the GUI exe finds the CLI exe in its own folder, the CLI exe uses sys.executable. From source
(tests, development): `python -m lite.cli worker ...` with the project folder on PYTHONPATH.
"""
from __future__ import annotations

import os
import sys

CLI_NAME = "donghua-dl-cli"


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def cli_executable() -> str:
    """The console binary that runs `worker ...` (frozen builds only)."""
    me = os.path.basename(sys.executable).lower()
    if me.startswith(CLI_NAME):
        return sys.executable
    return os.path.join(os.path.dirname(sys.executable), CLI_NAME + (".exe" if os.name == "nt" else ""))


def command(*args) -> list:
    if frozen():
        return [cli_executable(), "worker", *args]
    return [sys.executable, "-m", "lite.cli", "worker", *args]


def env_extra() -> dict:
    """Environment the worker process needs on top of the engine's (source runs: the project folder on PYTHONPATH)."""
    if frozen():
        return {}
    old = os.environ.get("PYTHONPATH", "")
    return {"PYTHONPATH": project_root() + (os.pathsep + old if old else "")}
