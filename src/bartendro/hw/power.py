"""The Pi's power and heat warnings (under-voltage, throttling), watched and written to the event log.

A weak 5 V supply - easy with the Pi on the router board's power and several pumps starting at once -
makes the Pi slow down, garble serial traffic or fail to boot. The firmware keeps flags for it:
`vcgencmd get_throttled`, bits 0-3 "now" and bits 16-19 "has happened since boot". The kernel also
logs "Undervoltage detected!", but the system journal is in memory on the Pi and lost at reboot;
the event log (Admin > Log) is kept.

`Watcher` reads the flags every few seconds and logs each change: a warning when a problem starts
(or happened between two reads, caught by the since-boot bits), a line when it's over, and at start
a warning if it already happened since boot. Off a Pi (no vcgencmd) it does nothing.

`Watcher.status()` says it in plain words for the pages: a tag at the top of every page while the
Pi is slowed down, and a box on the Admin pages with what to check and how often the voltage was low
in the last days. That comes from the event log: a restart clears the Pi's own flags, so without it
a problem that keeps coming back looks new every time.
"""

from __future__ import annotations

import contextlib
import logging
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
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
LOW_VOLTAGE = 1 << 0
SLOWED = 1 << 0 | 1 << 1 | 1 << 2  # what the tag on every page is for
HOT = 1 << 3
TAG_SECONDS = 60       # the tag stays this long after the last time: dips of a few seconds come in runs
HISTORY_DAYS = 7
STARTING_SECONDS = 600  # a dip found this soon after the Pi started happened today, while it started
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


def just_started() -> bool:
    """Whether this computer started a few minutes ago."""
    try:
        return float(Path("/proc/uptime").read_text().split()[0]) < STARTING_SECONDS
    except (OSError, ValueError, IndexError):
        return False


def low_voltage_times(event_log: Path) -> dict[date, datetime]:
    """{day: the last time that day} the event log says the voltage was low. Not its "has happened
    since the Pi started" lines: those are written when the app starts, maybe days later."""
    out: dict[date, datetime] = {}
    for path in [event_log.with_name(f"{event_log.name}.{n}") for n in (3, 2, 1)] + [event_log]:
        with contextlib.suppress(OSError), path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                if (f" WARNING {__name__}: power: " in line and names(LOW_VOLTAGE)[0] in line
                        and "has happened since" not in line):
                    with contextlib.suppress(ValueError):
                        at = datetime.fromisoformat(line[:19])
                        out[at.date()] = max(at, out.get(at.date(), at))
    return out


def clock_time(at: datetime) -> str:
    """"Dec 21 at 4:34 pm" (strftime has no portable way to leave out the leading zeros)."""
    return f"{at:%b} {at.day} at {at.hour % 12 or 12}:{at:%M} {'am' if at.hour < 12 else 'pm'}"


def in_words(flags: int) -> tuple[str, str]:
    """(what is or was wrong, what to do about it) for the Admin pages, or two empty strings."""
    before = flags >> SINCE_BOOT_SHIFT
    said = []
    if flags & LOW_VOLTAGE:
        said.append("The Pi's voltage is low right now, so it runs at less than half speed.")
    elif before & LOW_VOLTAGE:
        said.append("The Pi's voltage was low at some point since it started. It's fine now.")
    if flags & HOT:
        said.append("The Pi is too hot right now and slows itself down.")
    elif before & HOT:
        said.append("The Pi was too hot at some point since it started. It's fine now.")
    if not said and flags & SLOWED:
        said.append("The Pi is slowed down right now.")
    elif not said and before & SLOWED:
        said.append("The Pi was slowed down at some point since it started. It's fine now.")
    todo = []
    if (flags | before) & LOW_VOLTAGE:
        todo.append("Low voltage slows the Pi down, can keep it from starting and can damage the SD card. Check "
                    "the Pi's connection to the router board, the router board's fuse (F1) and the 5 V supply.")
    if (flags | before) & HOT:
        todo.append("Give the Pi more air.")
    return " ".join(said), " ".join(todo)


def changes(before: int | None, after: int, starting: bool = False) -> list[tuple[int, str]]:
    """Log lines (level, text) for a change of flags. `before` None = the first read; `starting`:
    the Pi itself started only just now."""
    if before is None:
        happened = names(after, since_boot=True)
        now = names(after)
        if now:
            return [(logging.WARNING, f"power: {', '.join(now)} now (throttled=0x{after:x})")]
        if happened:
            when = "while the Pi started" if starting else "has happened since the Pi started"
            text = f"power: {', '.join(happened)} {when} (throttled=0x{after:x})"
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
    `busy()`: whether the bot is pouring, added to the warnings. `event_log`: where earlier low
    voltage is looked up, once, at the start. `on_change(status)` is called from the background
    thread whenever status() says something new."""

    def __init__(self, read: Callable[[], int | None] = read_flags, interval: float = POLL_SECONDS,
                 busy: Callable[[], bool] | None = None, event_log: Path | None = None):
        self.read = read
        self.interval = interval
        self.busy = busy
        self.flags: int | None = None
        self.on_change: Callable[[dict], None] | None = None
        self._low = low_voltage_times(event_log) if event_log else {}  # day -> last time that day
        self._tag = ""                       # what the last trouble was...
        self._tag_until = 0.0                # ...and how long to show it (time.monotonic)
        self._told: dict | None = None       # the status on_change was last given
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def check(self) -> None:
        flags = self.read()
        if flags is None:
            return
        pouring = ""
        with contextlib.suppress(Exception):
            pouring = " while pouring" if self.busy and self.busy() else ""
        starting = self.flags is None and just_started()
        for level, text in changes(self.flags, flags, starting):
            log.log(level, text + (pouring if level >= logging.WARNING else ""))
        # what is wrong now, or was for a moment since the last look
        trouble = flags & NOW_MASK
        if self.flags is not None or starting:
            trouble |= (flags & ~(self.flags or 0)) >> SINCE_BOOT_SHIFT & NOW_MASK
        if trouble & LOW_VOLTAGE:
            at = datetime.now()
            self._low = {**self._low, at.date(): at}
        if trouble & SLOWED:
            self._tag = "Low power" if trouble & LOW_VOLTAGE else "Running slow"
            self._tag_until = time.monotonic() + TAG_SECONDS
        self.flags = flags
        status = self.status()
        if status != self._told:
            self._told = status
            if self.on_change:
                self.on_change(status)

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

    def history(self) -> str:
        """How often the voltage was low lately, or "" if it wasn't."""
        first = datetime.now().date() - timedelta(days=HISTORY_DAYS - 1)
        days = {day: at for day, at in self._low.items() if day >= first}
        if not days:
            return ""
        return (f"Low voltage on {len(days)} of the last {HISTORY_DAYS} days, "
                f"last on {clock_time(max(days.values()))}.")

    def status(self) -> dict | None:
        """For the pages, or None (not watching). `tag`: for the top of every page, "" when all is
        well; the rest is for Admin: problems now and since the Pi started, and the same in words."""
        if self.flags is None:
            return None
        text, todo = in_words(self.flags)
        return {"now": names(self.flags), "since_boot": names(self.flags, since_boot=True),
                "flags": f"0x{self.flags:x}", "text": text, "todo": todo, "history": self.history(),
                "tag": self._tag if time.monotonic() < self._tag_until else ""}
