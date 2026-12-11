"""Where the ledger lives and how the rest of the plugin reaches it.

The database sits in ``<hermes home>/plugin-data/job-ledger/jobs.db`` (``plugin_storage``
owns that path, so a profile switch or a plugin update never moves it). Importing this
module outside Hermes — a unit test, a script — falls back to ``$HERMES_HOME`` or
``~/.hermes`` so the same code runs in both places.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Optional

from .ledger import JobLedger

_LOCK = threading.Lock()
_LEDGER: Optional[JobLedger] = None


def ledger_path() -> Path:
    try:
        from plugins.plugin_storage import plugin_data_dir  # type: ignore

        return Path(plugin_data_dir("job-ledger")) / "jobs.db"
    except Exception:
        home = os.environ.get("HERMES_HOME") or os.environ.get("HERMES_RUNTIME_DIR")
        base = Path(home) if home else Path.home() / ".hermes"
        return base / "plugin-data" / "job-ledger" / "jobs.db"


def get_ledger() -> JobLedger:
    """The process-wide ledger handle."""
    global _LEDGER
    with _LOCK:
        if _LEDGER is None:
            _LEDGER = JobLedger(ledger_path())
        return _LEDGER


def reset_ledger() -> None:
    """Drop the cached handle (tests, and a profile switch in the same process)."""
    global _LEDGER
    with _LOCK:
        if _LEDGER is not None:
            _LEDGER.close()
        _LEDGER = None


__all__ = ["get_ledger", "ledger_path", "reset_ledger"]
