"""The Pi's power and heat warnings (under-voltage, throttling), watched and written to the event log.

A weak 5 V supply - easy with the Pi on the router board's power and several pumps starting at once -
makes the Pi slow down, garble serial traffic or fail to boot. The firmware keeps flags for it:
`vcgencmd get_throttled`, bits 0-3 "now" and bits 16-19 "has happened since boot". The kernel also
logs "Undervoltage detected!", but the system journal is in memory on the Pi and lost at reboot;
the event log (Admin > Log) is kept.

`Watcher` reads the flags every few seconds and logs each change: a warning when a problem starts
(or happened between two reads, caught by the since-boot bits), a line when it's over, and at start
a warning if it already happened since boot. Off a Pi (no vcgencmd) it does nothing.
"""

from __future__ import annotations

import contextlib
import logging
import shutil
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

POLL_SECONDS = 5.0
SINCE_BOOT_SHIFT = 16  # bit n "now" <-> bit n + 16 "has happened since boot"
PROBLEMS = {  # bit: what it means
    0: "under-voltage",
    1: "CPU speed capped",
    2: "throttled",
    3: "temperature limit",
}
NOW_MASK = sum(1 << b for b in PROBLEMS)
HWMON_GLOB = "/sys/class/hwmon/hwmon*/name"


def read_vcgencmd() -> int | None:
    """The throttled flags from `vcgencmd get_throttled`, or None (not a Pi, or it failed)."""
    exe = shutil.which("vcgencmd")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "get_throttled"], capture_output=True, text=True, timeout=5,
                             check=False).stdout
        return int(out.strip().split("=", 1)[1], 16)
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        return None


def read_hwmon() -> int | None:
    """Under-voltage now (bit 0 only) from the kernel's rpi_volt sensor, or None if there isn't one."""
    for name in Path("/").glob(HWMON_GLOB.lstrip("/")):
        with contextlib.suppress(OSError, ValueError):
            if name.read_text().strip() == "rpi_volt":
                return int((name.parent / "in0_lcrit_alarm").read_text().strip()) & 1
    return None


def read_flags() -> int | None:
    flags = read_vcgencmd()
    return flags if flags is not None else read_hwmon()


def names(flags: int, since_boot: bool = False) -> list[str]:
    shift = SINCE_BOOT_SHIFT if since_boot else 0
    return [text for bit, text in PROBLEMS.items() if flags >> (bit + shift) & 1]


def changes(before: int | None, after: int) -> list[tuple[int, str]]:
    """Log lines (level, text) for a change of flags. `before` None = the first read."""
    if before is None:
        happened = names(after, since_boot=True)
        now = names(after)
        if now:
            return [(logging.WARNING, f"power: {', '.join(now)} now (throttled=0x{after:x})")]
        if happened:
            text = f"power: {', '.join(happened)} has happened since the Pi started (throttled=0x{after:x})"
            return [(logging.WARNING, text)]
        return []
    out = []
    started = names(after & ~before & NOW_MASK)
    ended = names(before & ~after & NOW_MASK)
    blips = [n for n in names(after & ~before, since_boot=True) if n not in names(after) and n not in ended]
    if started:
        out.append((logging.WARNING, f"power: {', '.join(started)} (throttled=0x{after:x})"))
    if blips:
        out.append((logging.WARNING, f"power: {', '.join(blips)} for a moment, between checks (throttled=0x{after:x})"))
    if ended:
        out.append((logging.INFO, f"power: {', '.join(ended)} over (throttled=0x{after:x})"))
    return out


class Watcher:
    """Reads the flags every `interval` seconds in a background thread and logs changes.
    `busy()`: whether the bot is pouring, added to the warnings."""

    def __init__(self, read: Callable[[], int | None] = read_flags, interval: float = POLL_SECONDS,
                 busy: Callable[[], bool] | None = None):
        self.read = read
        self.interval = interval
        self.busy = busy
        self.flags: int | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def check(self) -> None:
        flags = self.read()
        if flags is None:
            return
        pouring = ""
        with contextlib.suppress(Exception):
            pouring = " while pouring" if self.busy and self.busy() else ""
        for level, text in changes(self.flags, flags):
            log.log(level, text + (pouring if level >= logging.WARNING else ""))
        self.flags = flags

    def start(self) -> bool:
        """Start watching; False (and nothing started) when the flags can't be read here."""
        if self.read() is None:
            return False
        self._thread = threading.Thread(target=self._run, name="power-watch", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while True:
            try:
                self.check()
            except Exception:  # keep watching whatever happens
                log.exception("power watch")
            if self._stop.wait(self.interval):
                return

    def status(self) -> dict | None:
        """For the admin page: problems now and since the Pi started, or None (not watching)."""
        if self.flags is None:
            return None
        return {"now": names(self.flags), "since_boot": names(self.flags, since_boot=True),
                "flags": f"0x{self.flags:x}"}
