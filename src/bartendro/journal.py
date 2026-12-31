"""The Pi's system journal (`journalctl`), for Admin > Log > System log: looking into a boot that
went wrong, or the network, from a tablet - no laptop or SSH.

Earlier boots are only there if the journal is kept on the SD card (docs/pi-setup.md, "A Pi that
sometimes doesn't boot"); by default it's in memory and lost at reboot. Reading it needs the
`adm` or `systemd-journal` group (the service gets systemd-journal: deploy/pi/install-service.sh).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import datetime

TIMEOUT = 20
LIMIT = 500  # lines shown on the page; the download has the whole boot
OLDEST_BOOT = -50
PRIORITIES = ["emerg", "alert", "crit", "error", "warning", "notice", "info", "debug"]
_BOOT_LINE = re.compile(r"^\s*(-?\d+)\s+[0-9a-f]{32}\s+(.*?)\s*$")
_DATE = re.compile(r"\w{3} (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")


class JournalError(Exception):
    pass


def available() -> bool:
    return shutil.which("journalctl") is not None


def _run(args: list[str]) -> str:
    exe = shutil.which("journalctl")
    if not exe:
        raise JournalError("journalctl isn't installed here")
    try:
        p = subprocess.run([exe, "--no-pager", *args], capture_output=True, text=True, timeout=TIMEOUT,
                           check=False, errors="replace")
    except (OSError, subprocess.SubprocessError) as e:
        raise JournalError(str(e)) from e
    if p.returncode != 0 and not p.stdout:
        raise JournalError(p.stderr.strip() or f"journalctl failed ({p.returncode})")
    return p.stdout


def boots() -> list[dict]:
    """The boots the journal has, newest first: {"index": 0 / -1 / ..., "first": ..., "last": ...}."""
    out = []
    for line in _run(["--list-boots"]).splitlines():
        m = _BOOT_LINE.match(line)
        if m:
            dates = _DATE.findall(m.group(2))
            first, last = (dates + ["", ""])[:2]
            out.append({"index": int(m.group(1)), "first": first, "last": last})
    return sorted(out, key=lambda b: -b["index"])


def check_boot(boot: int) -> int:
    if not OLDEST_BOOT <= boot <= 0:
        raise JournalError(f"boot {boot}: use 0 (this boot) back to {OLDEST_BOOT}")
    return boot


def _since_boot(us: str) -> str:
    s = int(us) / 1e6
    if s < 60:
        return f"{s:.1f} s"
    m, s = divmod(int(s), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _message(value) -> str:
    if isinstance(value, list):  # not valid UTF-8: journalctl sends the bytes
        return bytes(v for v in value if isinstance(v, int) and 0 <= v < 256).decode("utf-8", "replace")
    return "" if value is None else str(value)


def entries(boot: int = 0, warnings_only: bool = False, limit: int = LIMIT) -> list[dict]:
    """The last `limit` entries of a boot, newest first."""
    args = ["-b", str(check_boot(boot)), "-n", str(limit), "-o", "json",
            "--output-fields=PRIORITY,SYSLOG_IDENTIFIER,_COMM,MESSAGE"]
    if warnings_only:
        args += ["-p", "warning"]
    out = []
    for line in _run(args).splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        try:
            prio = PRIORITIES[int(e.get("PRIORITY", 6))]
        except (ValueError, IndexError):
            prio = "info"
        when = e.get("__REALTIME_TIMESTAMP")
        out.append({
            "time": datetime.fromtimestamp(int(when) / 1e6).strftime("%Y-%m-%d %H:%M:%S") if when else "",
            "since_boot": _since_boot(e["__MONOTONIC_TIMESTAMP"]) if e.get("__MONOTONIC_TIMESTAMP") else "",
            "level": prio,
            "source": e.get("SYSLOG_IDENTIFIER") or e.get("_COMM") or "",
            "text": _message(e.get("MESSAGE")),
        })
    return out[::-1]


def text(boot: int = 0) -> str:
    """A whole boot as text, for downloading."""
    return _run(["-b", str(check_boot(boot)), "-o", "short-iso"])
