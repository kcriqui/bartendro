"""A small state file shared by every process that drives the router (web app, bartendro-hw).

It holds when the router was last reset (see RouterSelect.reset) and what the last discovery
found (see Driver.connect), so a new process can reuse the dispensers instead of resetting them.
Losing it is harmless: the next process just runs a full discovery.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path

log = logging.getLogger(__name__)

DEFAULT_PATH = Path(tempfile.gettempdir()) / "bartendro-hw.json"


class HwState:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path or os.environ.get("BARTENDRO_HW_STATE") or DEFAULT_PATH)

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def update(self, **values) -> None:
        data = self.load()
        data.update(values)
        text = json.dumps(data).encode()
        # Written in place (no rename, no O_CREAT on an existing file): the web app and
        # bartendro-hw may run as different users, and /tmp is sticky.
        try:
            try:
                fd = os.open(self.path, os.O_WRONLY | os.O_TRUNC)
            except FileNotFoundError:
                fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
                os.fchmod(fd, 0o666)
            with os.fdopen(fd, "wb") as f:
                f.write(text)
        except OSError as e:
            log.warning("could not save %s: %s", self.path, e)
