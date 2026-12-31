"""Shutting the Pi down, or restarting it, from the Admin page: pulling the plug while something
is being written can damage the SD card.

The app runs as an ordinary user. deploy/pi/install-service.sh lets that user run these two
commands as root with sudo, word for word as they are here, and nothing else.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

SYSTEMCTL = "/usr/bin/systemctl"
SHUT_DOWN = [SYSTEMCTL, "poweroff"]
RESTART = [SYSTEMCTL, "reboot"]
MODEL = Path("/proc/device-tree/model")


class TurnOffError(Exception):
    """The Pi wouldn't shut down or restart."""


def on_a_pi(model: Path = MODEL) -> bool:
    """Whether this computer is a Raspberry Pi: never offer to turn off someone's PC."""
    try:
        return "Raspberry Pi" in model.read_text(errors="replace")
    except OSError:
        return False


def turn_off(restart: bool = False) -> None:
    """Ask systemd to shut the Pi down (or restart it). Returns once it has agreed: it then stops
    this program like any other, with a SIGTERM."""
    try:
        r = subprocess.run(["sudo", "-n", *(RESTART if restart else SHUT_DOWN)], capture_output=True,
                           text=True, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        raise TurnOffError(str(e)) from e
    if r.returncode:
        raise TurnOffError(r.stderr.strip() or f"systemctl failed ({r.returncode})")
