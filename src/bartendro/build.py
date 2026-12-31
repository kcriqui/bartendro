"""Which build of the software this is, for the corner of every page."""

from __future__ import annotations

import subprocess
from datetime import datetime
from pathlib import Path

PACKAGE = Path(__file__).parent


def build_time(package: Path = PACKAGE) -> datetime | None:
    """When this code was built: the time in the package's BUILD file (the Dockerfile writes one),
    or the last commit's time in a git clone (a bot: it changes with each `git pull`). In the time
    zone it was made in. None if neither says."""
    try:
        text = (package / "BUILD").read_text()
    except OSError:
        root = package.parents[1]  # src/bartendro in a clone
        if not (root / ".git").exists():
            return None
        try:
            text = subprocess.run(["git", "-C", str(root), "log", "-1", "--format=%cI"],
                                  capture_output=True, text=True, timeout=10, check=True).stdout
        except (OSError, subprocess.SubprocessError):
            return None
    try:
        return datetime.fromisoformat(text.strip())
    except ValueError:
        return None


def build_label() -> str:
    """The build date and time; "" if unknown. To become the release number (__version__) once
    this version of the software is released."""
    built = build_time()
    return f"{built:%Y-%m-%d %H:%M}" if built else ""
