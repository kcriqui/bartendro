"""The bot's event log: errors and notable events, kept across restarts so a bot that misbehaved
at a party can be looked into afterwards (admin Log page, or the file next to the database).

Everything the app logs at INFO or above under "bartendro" (state changes, pours, discoveries,
router resets, errors with tracebacks). Per-try packet failures are DEBUG and stay out: the
15-port router garbles a few percent of packets and the driver retries them; each pour's line
says how many packets needed a retry.
"""

from __future__ import annotations

import contextlib
import logging
import logging.handlers
import re
from pathlib import Path

log = logging.getLogger(__name__)

FILE_NAME = "bartendro-events.log"
MAX_BYTES = 500_000  # x (1 + BACKUPS) files: ~2 MB, a few thousand drinks
BACKUPS = 3
FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_ENTRY_START = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")


def setup(path: Path) -> Path | None:
    """Write the event log to `path` (rotated). None if it can't be opened."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=BACKUPS,
                                                       encoding="utf-8")
    except OSError as e:
        log.warning("event log %s: %s - not keeping one", path, e)
        return None
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter(FORMAT))
    logger = logging.getLogger("bartendro")
    logger.addHandler(handler)
    if logger.getEffectiveLevel() > logging.INFO:
        logger.setLevel(logging.INFO)
    return path


def entries(path: Path, limit: int = 300, errors_only: bool = False) -> list[dict]:
    """The newest `limit` entries (newest first), from the current file and the last rotated one.
    An entry is one log line plus any lines after it that aren't new entries (tracebacks)."""
    lines: list[str] = []
    for f in (path.with_name(path.name + ".1"), path):
        with contextlib.suppress(OSError):
            lines += f.read_text(encoding="utf-8", errors="replace").splitlines()
    out: list[dict] = []
    for line in lines:
        if _ENTRY_START.match(line) or not out:
            parts = line.split(" ", 3)
            level = parts[2] if len(parts) > 2 else ""
            out.append({"time": " ".join(parts[:2])[:19], "level": level,
                        "text": parts[3] if len(parts) > 3 else line, "more": []})
        else:
            out[-1]["more"].append(line)
    if errors_only:
        out = [e for e in out if e["level"] in ("WARNING", "ERROR", "CRITICAL")]
    return out[::-1][:limit]
