"""Talks to the dispensers through the router board. Python 3 port of
ui/bartendro/router/driver.py (RouterDriver); behaviour kept the same unless noted.

Dispensers are addressed by *index* (0 .. count-1, in the order they were found).
The driver maps an index to the router port it is plugged into and to the dispenser's
own id (stored in its EEPROM, used in every packet).
"""

from __future__ import annotations

import collections
import logging
import time
from dataclasses import dataclass
from typing import NamedTuple

from . import protocol as p

log = logging.getLogger(__name__)

MAX_DISPENSERS = 15
DEFAULT_TIMEOUT = 2.0  # seconds
DISPENSER_DEFAULT_VERSION = 2  # v2 firmware does not answer GET_VERSION

# From ui/bartendro/mixer.py
TICKS_PER_ML = 2.78
# A calibration outside this is a typo, not a pump: 100 ticks/ml turned a 30 ml shot into a litre.
MIN_TICKS_PER_ML, MAX_TICKS_PER_ML = 1.0, 10.0
FULL_SPEED = 255
HALF_SPEED = 166
SLOW_DISPENSE_THRESHOLD = 20  # ml: smaller amounts are poured at half speed
MAX_DISPENSE_ML = 1000

# Mixing (new): spreading the shorter pours over the longest one. See pour_schedule().
MIXING = ("matched", "pulsed", "together", "off")
DEFAULT_PULSES = 6
DEFAULT_TICKS_PER_SECOND = 27  # pump speed at full speed: 26-29 measured dry on a real bot (2026-12-12)
MIN_PULSE_TICKS = 6  # ~2 ml: smaller bursts aren't worth a stop and start
NEARLY_LONGEST = 0.9  # pours at least this long (vs the longest) run in one go

# Pump speed vs PWM duty, as a fraction of full speed, for pumps whose own speed hasn't been
# measured yet (2026-12-12: measure_speeds, two pumps dry, 3 runs each, every point within ~5%;
# the pumps differed by ~10%). A gear motor isn't linear: below ~112 it stops, and 112 stalled
# even after a kick start, so "matched" pours use MIN_SPEED and up. Volumes don't depend on this
# (a pump stops at its tick count); timing does.
SPEED_CURVE = ((128, 0.38), (160, 0.55), (192, 0.66), (255, 1.0))
MIN_SPEED = 128
KICK_BELOW = FULL_SPEED  # slower bursts start at full speed for KICK_SECONDS, then drop: gear
#                          motors stick (pump #1 didn't start at 192 from rest, 2026-12-12)
KICK_SECONDS = 0.2
KICK_LATE = 0.5  # s past due: skip the slow-down (the burst might have finished by then)

# Speed calibration while cleaning (measure_speeds): each pump runs CAL_STEP_SECONDS at each speed.
CAL_SPEEDS = (255, 192, 160, 128)
CAL_STEP_SECONDS = 3.0
KICK_MIN_TICKS = 30  # a burst must outlast the kick by far: a speed change after the burst has
#                      finished would start the motor with no tick target (it would run on).
#                      Shorter slow bursts run at full speed instead (< 1.5 s; unkicked they may not start)

STATUS_SILENCE_WARN = 2.0  # s of failed status checks on one pump before the pour loop says so
STATUS_SILENCE_GIVE_UP = 10.0  # ...before the pump counts as dead (dozens of tries: not just motor noise)
# A start or speed command's ACK takes ~15 ms. Waiting the full timeout for a lost one meant
# asking "did it arrive?" 2 s later, after a short burst had come and gone (see _send_start).
START_ACK_TIMEOUT = 0.1
FASTEST_TICKS_PER_SECOND = 40  # no pump turns faster (26-29 measured dry): n ticks last at least n / this
RETRIES = 3  # tries per command: ~4% of exchanges with a reply fail on the 15-port router
RESUME_PING_TIMEOUT = 0.2  # s: an ACK takes a few ms; a dispenser in id mode never sends one
# How long the "dispense" LEDs take to fade from red to blue: 50 steps of 10 sync toggles, one per
# 9 x 1024 clock cycles (firmware/router/router.c, dispenser/led.c), so 0.58 s at 8 MHz.
LED_TO_BLUE = 50 * 10 * 9 * 1024 / 8e6
# ...on a router not known to be fast. 7 x as long, not 8 x: at 1 MHz that is 7/8 of the way, and
# on a fast router after all it is 3.5 rounds, which ends at blue too.
LED_TO_BLUE_SLOW = 7 * LED_TO_BLUE
DISCOVERY_RETRIES = 5  # the old code retried forever on garbled id replies


class DriverError(Exception):
    pass


class OverCurrentError(DriverError):
    """A pump stalled (current sense tripped)."""


@dataclass
class Dispenser:
    index: int  # 0-based: pump #index+1 (see Driver.number_by_port)
    port: int  # router port 0-14
    id: int  # id stored in the dispenser
    # Firmware version: 2 (before 2014; on V2 boards - the firmware refuses the wrong board) never
    # answers GET_VERSION. A bot can mix V2 and V3 boards: each is asked (the old app asked #1 only).
    version: int = DISPENSER_DEFAULT_VERSION

    @property
    def reverses(self) -> bool:
        """Whether it can run backwards: the old app offered reverse on firmware 3+ only."""
        return self.version > DISPENSER_DEFAULT_VERSION


class Driver:
    """`serial` is a pyserial-like object (read/write/reset_input_buffer/reset_output_buffer/
    timeout attribute); `router` is a RouterSelect (or the simulator's stand-in);
    `status_led` is optional. `ports` is how many router ports to scan (3 on the mini-router)."""

    def __init__(self, serial, router, status_led=None, ports: int = MAX_DISPENSERS, state=None):
        if not 1 <= ports <= MAX_DISPENSERS:
            raise DriverError(f"ports must be 1-{MAX_DISPENSERS}, not {ports}")
        self.ser = serial
        self.router = router
        self.status_led = status_led
        self.ports = ports
        self.state = state  # HwState: the last discovery, reused by connect()
        self.timeout = DEFAULT_TIMEOUT  # s to wait for an ACK or a reply packet
        self.retries = RETRIES  # tries for each command (see _exchange)
        # exchanges sent, retries, commands that failed every try, and why tries failed
        self.stats: collections.Counter = collections.Counter()
        self.dispensers: list[Dispenser] = []  # the ones that answer; get one with _at(index)
        self.by_port = False  # number them by router port instead of in the order found
        self.version = DISPENSER_DEFAULT_VERSION
        self.startup_log: list[str] = []
        self.id_conflicts: list[tuple[int, list[int]]] = []  # (id, ports)

    # ------------------------------------------------------------------ setup

    def count(self) -> int:
        return len(self.dispensers)

    def indexes(self) -> list[int]:
        """The indexes of the dispensers that answer. By port, there can be gaps."""
        return [d.index for d in self.dispensers]

    def missing(self) -> list[int]:
        """The indexes that don't answer. Only known when dispensers are numbered by port."""
        return sorted(set(range(self.ports)) - set(self.indexes())) if self.by_port else []

    def number_by_port(self, by_port: bool) -> None:
        """Number the dispensers by router port (port n is #n+1), for a bot with a pump on every
        port: one that is missing leaves a gap, and the others keep their numbers and bottles.
        Otherwise, and until this is called, in the order found, as in the old app."""
        self.by_port = by_port
        self._keep(self.dispensers)

    def _log_startup(self, txt: str) -> None:
        log.info(txt)
        self.startup_log.append(txt)

    def discover(self) -> list[Dispenser]:
        """Reset the router and find the dispensers on every port."""
        self.startup_log = []
        watch = self._watch_reset() if self.state is not None else None
        self.dispensers = []
        self.id_conflicts = []
        self.set_status_color(0, 0, 1)
        self.router.reset(watch)

        # Prime the line.
        self.ser.write(bytes([170, 170, 170]))
        time.sleep(0.001)
        self.ser.timeout = 0.01

        for port in range(self.ports):
            self.router.select(port)
            time.sleep(0.01)
            for _attempt in range(DISCOVERY_RETRIES):
                self.ser.reset_input_buffer()
                # Each '?' makes the dispenser send its id. Ask three times, one '?' at a time:
                # sent as one "???" burst, a dispenser's reply overlaps the next '?' and the
                # 15-port router's software relay garbles it (seen on a Pi 4, 2026-12-12).
                data = b""
                for _ in range(3):
                    self.ser.write(b"?")
                    data += self.ser.read(1)
                hexs = " ".join(f"{b:02X}" for b in data)
                if len(data) == 3:
                    if not (data[0] == data[1] == data[2]):
                        self._log_startup(f"port {port}: {hexs} -- inconsistent, retrying")
                        continue
                    if data[0] == 0:
                        self._log_startup(f"port {port}: ignoring dispenser id 0")
                        break
                    d = Dispenser(index=0, port=port, id=data[0])
                    self._keep([*self.dispensers, d])
                    self._log_startup(f"port {port}: found dispenser id {d.id:02X} -> #{d.index + 1}")
                    break
                elif data:  # even one byte: something is there (a lost id reply mustn't drop a pump)
                    self._log_startup(f"port {port}: {hexs} -- short reply, retrying")
                    time.sleep(0.5)
                else:
                    break  # nothing on this port
            else:
                self._log_startup(f"port {port}: no consistent reply after {DISCOVERY_RETRIES} tries")

        # 0xFF ends the id phase: dispensers switch to packet mode.
        if self.dispensers:
            self.router.select(self.dispensers[0].port)
        self.ser.timeout = self.timeout
        self.ser.write(b"\xff")

        self._ask_versions()  # first: two empty jacks would look like two dispensers with one id
        self._handle_id_conflicts()

        if self.dispensers:
            self._set_version()
            log.info("dispenser firmware: %s", ", ".join(f"#{d.index + 1} v{d.version}"
                                                         for d in self.dispensers))
            self.led_idle()
        if self.state is not None:
            self.state.update(dispensers=[[d.port, d.id, d.version] for d in self.dispensers],
                              version=self.version)
        return self.dispensers

    def _watch_reset(self):
        """Get ready to time the router's next reset (RouterSelect.reset's `watch`), or None if
        there is no dispenser to time it by. A dispenser in packet mode ignores '?'; once the
        reset pulse has restarted it, it answers '?' with its id again."""
        def asked(port: int) -> int | None:
            self.router.select(port)
            self.ser.reset_input_buffer()
            self.ser.write(b"?")
            reply = self.ser.read(1)
            return reply[0] if reply and reply[0] not in (0, 0x3F) else None  # 3F: see _ask_versions

        self.ser.timeout = 0.02
        known = {d.port: d.id for d in self.dispensers}
        if not known:  # just switched on: they are waiting for '?', and nothing is saved yet
            known = next(({port: i} for port in range(self.ports)
                          if (i := asked(port)) is not None and asked(port) == i), {})
        self.ser.write(b"\xff")  # to packet mode, all of them
        time.sleep(0.02)
        # three will do: one may be the broken pump this reset is for
        quiet = {port: i for port, i in list(known.items())[:3] if asked(port) is None}
        if not quiet:
            return None

        def watch(seconds: float) -> float | None:
            started = time.monotonic()
            while time.monotonic() - started < seconds:
                for port, dispenser_id in quiet.items():
                    if asked(port) == dispenser_id:
                        return time.monotonic() - started
            return None
        return watch

    def _set_version(self) -> None:
        """`version` (shown by bartendro-hw, and the status LED's colours) follows dispenser #1,
        as in the old app."""
        self.version = self.dispensers[0].version if self.dispensers else DISPENSER_DEFAULT_VERSION
        if self.version > DISPENSER_DEFAULT_VERSION and self.status_led:
            self.status_led.swap_blue_green()

    def connect(self, resume: bool = True) -> list[Dispenser]:
        """Reuse the dispensers the last discovery found (any process) if they all still answer;
        otherwise discover. Saves a router reset, which on a 1 MHz router blocks the next reset
        for ~17 s (see router.py) - every bartendro-hw command used to reset."""
        saved = self.state.load() if self.state is not None else {}
        if resume and self.resume(saved.get("dispensers"), saved.get("version")):
            return self.dispensers
        return self.discover()

    def resume(self, known, version=None) -> bool:
        """Use dispensers found earlier ([[port, id], ...]) without resetting them: after a
        discovery they stay in packet mode, so a ping reaches them. False (and no dispensers)
        if the list is empty or unusable, or any of them doesn't answer."""
        self.startup_log = []
        self.id_conflicts = []
        self.dispensers = []
        try:
            # [port, id, version]; [port, id] from before versions were kept per dispenser
            found = [Dispenser(index=i, port=int(e[0]), id=int(e[1]),
                               version=int(e[2]) if len(e) > 2 else int(version or DISPENSER_DEFAULT_VERSION))
                     for i, e in enumerate(known or [])]
        except (TypeError, ValueError, IndexError):
            return False
        if not found or any(not 0 <= d.port < self.ports or not 0 < d.id < 255 for d in found):
            return False
        self._keep(found)
        self.ser.timeout = RESUME_PING_TIMEOUT
        try:
            # quiet: a dispenser that restarted (id mode) or was unplugged is expected here
            ok = all(self._send(d.index, p.body32(d.id, p.PING, 0), quiet=True) for d in found)
        finally:
            self.ser.timeout = self.timeout
        if not ok:
            self.dispensers = []
            return False
        self._set_version()
        self._log_startup(f"reusing {len(found)} dispenser(s) from the last discovery: "
                          + ", ".join(f"port {d.port} id {d.id:02X}" for d in found))
        return True

    def _ask_versions(self) -> None:
        """Note each dispenser's firmware version, and drop what isn't a dispenser. An empty
        jack's open input can pick up our own '?' and pass for a dispenser with id 3F (seen on a
        15-pump bot, 2026-12-30). It can't ACK a packet, though; v2 firmware can, even if it has
        no version to give."""
        real = []
        for d in self.dispensers:
            version = self.get_version(d.index)
            if version < 0 and not self._answers(d.index):
                self._log_startup(f"port {d.port}: id {d.id:02X} doesn't answer commands: not a dispenser")
                continue
            d.version = max(DISPENSER_DEFAULT_VERSION, version)
            real.append(d)
        self._keep(real)

    def _answers(self, i: int) -> bool:
        return self._exchange(i, p.body32(self._id(i), p.PING, 0), reply=False, tries=None, quiet=True,
                              ack_timeout=RESUME_PING_TIMEOUT) is not None

    def _keep(self, dispensers: list[Dispenser]) -> None:
        """Go on with these dispensers only, and number them (see number_by_port)."""
        self.dispensers = dispensers
        for i, d in enumerate(self.dispensers):
            d.index = d.port if self.by_port else i

    def _handle_id_conflicts(self) -> None:
        """Two dispensers with the same id can't be told apart: flag them (their LEDs
        show the conflict) and drop them, like the old driver did."""
        counts = collections.Counter(d.id for d in self.dispensers)
        dups = [i for i, n in counts.items() if n > 1]
        if not dups:
            return
        for dup in dups:
            same = [d for d in self.dispensers if d.id == dup]
            self._log_startup(f"ERROR: dispenser id {dup:02X} on ports {[d.port for d in same]}")
            self.id_conflicts.append((dup, [d.port for d in same]))
            self._send(same[0].index, p.body8(dup, p.ID_CONFLICT, 0))
        self._keep([d for d in self.dispensers if d.id not in dups])

    # --------------------------------------------------------------- commands

    def ping(self, i: int) -> bool:
        return self._send(i, p.body32(self._id(i), p.PING, 0))

    def start(self, i: int) -> bool:
        return self._send(i, p.body8(self._id(i), p.SET_MOTOR_SPEED, 255, 1))  # repeating is harmless

    def stop(self, i: int) -> bool:
        return self._send(i, p.body8(self._id(i), p.SET_MOTOR_SPEED, 0))

    def set_motor_speed(self, i: int, speed: int) -> bool:
        """Change a running pump's speed. A tick dispense keeps its target; but a stopped pump
        would start and run on with no target (and say it isn't dispensing), so only call this
        on a pump that's dispensing. Sent once, with a short wait for the ACK: a retry seconds
        later could arrive after the burst has ended. False if no ACK came (it may have arrived)."""
        return self._exchange(i, p.body8(self._id(i), p.SET_MOTOR_SPEED, speed, 1), reply=False, tries=1,
                              quiet=True, ack_timeout=START_ACK_TIMEOUT) is not None

    def set_motor_direction(self, i: int, direction: int) -> bool:
        return self._send(i, p.body8(self._id(i), p.SET_MOTOR_DIRECTION, direction))

    def dispense_time(self, i: int, ms: int) -> bool:
        """Run the motor for `ms`. The firmware runs it in a busy loop and answers nothing until
        it's done, so we can't ask whether a command with a lost ACK arrived: resent only when
        the dispenser said it got our packet garbled (and so ignored it)."""
        return self._send_start(i, p.body32(self._id(i), p.TIME_DISPENSE, ms), can_ask=False)

    def dispense_ticks(self, i: int, ticks: int, speed: int = FULL_SPEED) -> bool:
        """Start a burst of `ticks`. The dispenser counts the ticks and stops itself; until then
        it ACKs and ignores another dispense. After a lost ACK we ask whether it is dispensing
        (see _send_start)."""
        return self._send_start(i, p.body16(self._id(i), p.TICK_SPEED_DISPENSE, ticks, speed),
                                min_seconds=ticks / FASTEST_TICKS_PER_SECOND)

    def is_dispensing(self, i: int) -> tuple[int, int]:
        """(dispensing, over_current); (-1, -1) if every try failed (motor noise, garbled relay):
        callers poll again."""
        # quiet: callers poll again a moment later, and say so if a pump stays silent; a lost
        # reply mustn't hold up the pour loop
        body = self._request(i, p.body8(self._id(i), p.IS_DISPENSING, 0), ack_timeout=0.1,
                             reply_timeout=0.1, quiet=True)
        return (body[2], body[3]) if body else (-1, -1)

    def update_liquid_levels(self) -> bool:
        return self._broadcast(p.body8(p.DEST_BROADCAST, p.UPDATE_LIQUID_LEVEL, 0))

    def get_liquid_level(self, i: int, quick: bool = False) -> int:
        """The sensor's reading at the last update_liquid_levels() (0-1023), -1 if there is no
        answer. `quick`: for a screen that asks again anyway: one short try, nothing in the log."""
        how = {"tries": 1, "quiet": True, "ack_timeout": 0.1, "reply_timeout": 0.1} if quick else {}
        body = self._request(i, p.body8(self._id(i), p.LIQUID_LEVEL, 0), **how)
        return _u16(body, 0) if body else -1

    def get_liquid_level_thresholds(self, i: int) -> tuple[int, int]:
        body = self._request(i, p.body8(self._id(i), p.GET_LIQUID_THRESHOLDS, 0))
        return (_u16(body, 0), _u16(body, 1)) if body else (-1, -1)

    def set_liquid_level_thresholds(self, i: int, low: int, out: int) -> bool:
        return self._send(i, p.body16(self._id(i), p.SET_LIQUID_THRESHOLDS, low, out))

    def get_saved_tick_count(self, i: int) -> int:
        body = self._request(i, p.body8(self._id(i), p.SAVED_TICK_COUNT, 0))
        return _u16(body, 0) if body else -1

    def flush_saved_tick_count(self) -> bool:
        return self._broadcast(p.body8(p.DEST_BROADCAST, p.FLUSH_SAVED_TICK_COUNT, 0))

    def get_version(self, i: int) -> int:
        # v2 firmware never answers: quiet, and a short wait for the reply
        body = self._request(i, p.body8(self._id(i), p.GET_VERSION, 0), ack_timeout=RESUME_PING_TIMEOUT,
                             reply_timeout=0.1, quiet=True)
        return _u16(body, 0) if body else -1

    def comm_test(self) -> bool:
        self.router.sync(False)
        first = self.dispensers[0].index if self.dispensers else 0
        return self._send(first, p.body8(self._id(first), p.COMM_TEST, 0), tries=1)

    def pattern_define(self, i: int, pattern: int) -> bool:
        return self._send(i, p.body8(self._id(i), p.PATTERN_DEFINE, pattern))

    def pattern_add_segment(self, i: int, red: int, green: int, blue: int, steps: int) -> bool:
        # not repeated: a segment that arrived twice would be added twice
        return self._send(i, p.body8(self._id(i), p.PATTERN_ADD_SEGMENT, red, green, blue, steps), tries=1)

    def pattern_finish(self, i: int) -> bool:
        return self._send(i, p.body8(self._id(i), p.PATTERN_FINISH, 0))

    # LEDs: broadcast with the sync line low, then raise it so all start together. That goes for
    # "off" too: a dispenser only changes its LEDs on a tick of the sync line, so with the line
    # stopped they stay lit in whatever colour they had.
    def _led(self, ptype: int) -> bool:
        self.router.sync(False)
        # Broadcasts get no ACK: send twice, as ~1% of packets reach the dispensers garbled.
        ok = self._broadcast(p.body8(p.DEST_BROADCAST, ptype, 0))
        time.sleep(0.005)
        ok = self._broadcast(p.body8(p.DEST_BROADCAST, ptype, 0)) and ok
        time.sleep(0.01)
        self.router.sync(True)
        return ok

    def led_off(self) -> bool:
        return self._led(p.LED_OFF)

    def led_not_running(self) -> bool:
        """Steady blue, as after power-on: there is power, but nobody is in charge. No pattern does
        that, so stop the clock when a fade gets to blue; the router and the dispensers then stay
        like that without us. Takes 0.6 s, or 4 s on a slow (1 MHz) router."""
        ok = self._led(p.LED_DISPENSE)
        time.sleep(LED_TO_BLUE if self.router.fast else LED_TO_BLUE_SLOW)
        self.router.sync(False)
        return ok

    def led_idle(self) -> bool:
        return self._led(p.LED_IDLE)

    def led_dispense(self) -> bool:
        return self._led(p.LED_DISPENSE)

    def led_complete(self) -> bool:
        return self._led(p.LED_DRINK_DONE)

    def led_clean(self) -> bool:
        return self._led(p.LED_CLEAN)

    def set_status_color(self, red: int, green: int, blue: int) -> None:
        if self.status_led:
            self.status_led.set_color(bool(red), bool(green), bool(blue))

    # ------------------------------------------------------------- high level

    def pour_ml(self, amounts: dict[int, float], always_fast: bool = False, poll: float = 0.1,
                timeout: float = 120.0, ticks_per_ml: dict[int, float] | None = None,
                mixing: str = "off", pulses: int = DEFAULT_PULSES,
                ticks_per_second: float = DEFAULT_TICKS_PER_SECOND, max_speed: int = FULL_SPEED,
                rates: dict[int, dict[int, float]] | None = None) -> dict[int, float]:
        """Pour {dispenser index: ml}, wait until all pumps stop, and return when each finished
        ({index: seconds after the start}, to within a status poll).
        Speeds as in mixer._dispense_recipe: amounts under 20 ml go at half speed.
        `ticks_per_ml` overrides the calibration per dispenser index (default TICKS_PER_ML).
        `mixing` (new; the old app always started every pump at once, "off"): "together" starts
        the shorter pours late so every pump finishes with the longest one; "pulsed" splits them
        into up to `pulses` bursts spread over the longest one's run, so the glass fills in
        proportion; "matched" runs every pump at once, each at the speed that makes it finish
        with the longest (no half-speed rule). Timing uses `ticks_per_second`, the pumps' speed at
        full speed, or a pump's own measured curve in `rates` ({index: {duty: ticks/s}}, from
        measure_speeds). `max_speed` caps every pump's PWM duty (less splashing).

        How: pour_jobs() turns the amounts into tick counts, pour_schedule() into bursts with
        start times, and a _Pour (below this class) sends them and watches the pumps."""
        jobs = pour_jobs(amounts, always_fast, ticks_per_ml, mixing, max_speed)
        pour = _Pour(self, pour_schedule(jobs, mixing, pulses, ticks_per_second, rates), timeout)
        try:
            while pour.pending or pour.running:
                if time.monotonic() > pour.deadline:
                    raise DriverError("pour did not finish in time; pumps stopped")
                now = pour.clock()
                pour.slow_down_due(now)
                pour.start_due(now)
                pour.check_running()
                pour.sleep_until_due(now, poll)
        except BaseException as e:
            # The pour is cut short: nothing more is started. The pumps already running finish
            # their bursts first, as in the old app (see _let_finish for why they can't just be
            # stopped), unless we're out of time or being interrupted. Then every pump we
            # started is told to stop; the stalled one has stopped itself and ignores commands
            # until reset.
            others = [i for i in pour.active if i != pour.stalled]
            if isinstance(e, Exception):
                self._let_finish([i for i in others if i != pour.dead], pour.deadline)
            self._stop_quietly(others)
            raise
        return pour.finished

    def measure_speeds(self, indexes: list[int], speeds: tuple[int, ...] = CAL_SPEEDS,
                       seconds: float = CAL_STEP_SECONDS, stagger: float = 0.05) -> dict[int, dict[int, float]]:
        """Time every pump in `indexes` at each PWM duty in `speeds` (all pumps at once, one speed
        after another; each runs about `seconds`): {index: {duty: ticks per second}}. A duty a
        pump didn't finish (stalled, or a slow-down that came too late) is left out. Runs below
        full speed start with a kick, like pours; the kick's ticks are estimated from the pump's
        full-speed rate and left out of the timing. Raises OverCurrentError on a stall."""
        scale = getattr(self.ser, "time_scale", 1.0)
        found: dict[int, dict[int, float]] = {i: {} for i in indexes}
        deadline = time.monotonic()  # of the step in progress
        try:
            for speed in speeds:
                kick = speed < FULL_SPEED
                ticks, started = self._start_speed_step(indexes, speed, seconds, stagger, found)
                deadline = time.monotonic() + (seconds * 4 + 5) / scale
                timed = self._end_kicks(started, speed, scale) if kick else dict(started)
                unfinished = self._time_speed_step(started, timed, ticks, speed, found, deadline, scale)
                if unfinished:
                    self._run_off_counts(unfinished, ticks, speed, seconds, scale)
        except Exception:
            self._let_finish(indexes, deadline)  # a stall: the others finish the step they are on
            raise
        finally:
            self._stop_quietly(indexes)
        return found

    def _start_speed_step(self, indexes: list[int], speed: int, seconds: float, stagger: float,
                          found: dict[int, dict[int, float]]) -> tuple[dict[int, int], dict[int, float]]:
        """measure_speeds: start every pump on a run of about `seconds` at `speed`, `stagger` s
        apart (below full speed, with a kick: it starts at full speed). Returns ({index: ticks it
        was asked for}, {index: when it started}); a pump whose start failed is only in the first."""
        kick = speed < FULL_SPEED
        ticks: dict[int, int] = {}
        started: dict[int, float] = {}
        for i in indexes:
            rate = found[i].get(FULL_SPEED, DEFAULT_TICKS_PER_SECOND) * speed_fraction(speed)
            ticks[i] = max(KICK_MIN_TICKS, round(rate * seconds))
            self.set_motor_direction(i, p.MOTOR_DIRECTION_FORWARD)
            if self.dispense_ticks(i, ticks[i], FULL_SPEED if kick else speed):
                started[i] = time.monotonic()
            time.sleep(stagger)
        return ticks, started

    def _end_kicks(self, started: dict[int, float], speed: int, scale: float) -> dict[int, float]:
        """measure_speeds: slow each kick-started pump to `speed` once its kick is over. Returns
        the pumps that can be timed, {index: when it started}: one slowed too late, or whose
        slow-down got no ACK, ran (or may run) at full speed, so its run says nothing about `speed`."""
        timed = dict(started)
        for i, at in started.items():
            time.sleep(max(0.0, at + KICK_SECONDS / scale - time.monotonic()))
            too_late = (time.monotonic() - at) * scale > KICK_SECONDS + KICK_LATE
            if too_late or not self.set_motor_speed(i, speed):
                timed.pop(i)
        return timed

    def _time_speed_step(self, started: dict[int, float], timed: dict[int, float], ticks: dict[int, int],
                         speed: int, found: dict[int, dict[int, float]], deadline: float,
                         scale: float) -> set[int]:
        """measure_speeds: ask the pumps in `started` until each has finished its run (or until
        `deadline`), and put the speed of each pump in `timed` into `found`. Returns the pumps
        still running. Raises OverCurrentError on a stall."""
        kick = speed < FULL_SPEED
        last_running: dict[int, float] = {}  # when each pump last said it was still running
        waiting = set(started)
        while waiting and time.monotonic() < deadline:
            for i in sorted(waiting):
                asked = time.monotonic()
                dispensing, over_current = self.is_dispensing(i)
                if over_current == 1:
                    raise OverCurrentError(f"pump #{i + 1} stalled (over current) at speed {speed}")
                if dispensing == 1:
                    last_running[i] = asked
                elif dispensing == 0:
                    waiting.discard(i)
                    if kick:
                        self._stop_quietly([i])  # in case its slow-down came after the burst
                    if i in timed:
                        ended = (last_running.get(i, asked) + asked) / 2  # between the last two polls
                        run_seconds = (ended - timed[i]) * scale
                        run_ticks = ticks[i]
                        if kick:  # leave the kick out: what it turned at full speed, and its time
                            full_speed_rate = found[i].get(FULL_SPEED, DEFAULT_TICKS_PER_SECOND)
                            run_ticks -= full_speed_rate * KICK_SECONDS
                            run_seconds -= KICK_SECONDS
                        if run_seconds > 0 and run_ticks > 0:
                            found[i][speed] = round(run_ticks / run_seconds, 1)
            time.sleep(0.02)
        return waiting

    def _run_off_counts(self, unfinished: set[int], ticks: dict[int, int], speed: int, seconds: float,
                        scale: float) -> None:
        """measure_speeds: pumps too slow at this speed (or whose tick sensor is dead). Stopping
        one would leave it part-way through its count (_let_finish), so its count is run off at
        full speed. Raises DriverError if one still doesn't finish."""
        for i in sorted(unfinished):
            log.warning("pump #%d didn't finish %d ticks at speed %d in time", i + 1, ticks[i], speed)
            self.start(i)
        left = self._let_finish(unfinished, time.monotonic() + (seconds + 5) / scale)
        self._stop_quietly(sorted(unfinished))
        if left:
            raise DriverError("pump " + ", ".join(f"#{i + 1}" for i in left)
                              + " didn't finish its run: it turns too slowly or doesn't count")

    def _let_finish(self, indexes, deadline: float) -> list[int]:
        """wait_finished(), for pumps about to be stopped: says which are stopped part-way.

        The firmware can't cancel a tick dispense. Speed 0 stops the motor, but the dispenser
        still counts itself as dispensing, with the rest of its count: it ACKs and ignores
        every new dispense, and the next speed command runs the old count off. The router's
        reset doesn't clear that; only its power does. So a pump is only stopped part-way when
        there is no other way, and Driver.stuck() finds the ones that were."""
        left = self.wait_finished(indexes, deadline)
        for i in left:
            log.error("pump #%d is being stopped part-way through its count: it will need its power "
                      "switched off and on", i + 1)
        return left

    def wait_finished(self, indexes, deadline: float) -> list[int]:
        """Wait (until `deadline`, a time.monotonic() value) for these pumps to finish the tick
        counts they are on; return the ones that didn't. Asks each at least once, and doesn't
        wait on for one that has stopped answering."""
        waiting = set(indexes)
        dead: set[int] = set()
        heard = dict.fromkeys(waiting, time.monotonic())  # when each last answered
        try:
            while waiting:
                for i in sorted(waiting):
                    dispensing, over_current = self.is_dispensing(i)
                    if dispensing == 0 or over_current == 1:
                        waiting.discard(i)
                    elif dispensing == 1:
                        heard[i] = time.monotonic()
                    elif time.monotonic() - heard[i] > STATUS_SILENCE_GIVE_UP:
                        waiting.discard(i)
                        dead.add(i)
                if not waiting or time.monotonic() >= deadline:
                    break
                time.sleep(0.1)
        except Exception:
            log.exception("could not wait for the running pumps to finish")
        return sorted(waiting | dead)

    def stuck(self) -> list[int]:
        """Indexes of the dispensers that say they are dispensing. Ask when nothing should be:
        after a discovery (the router's reset stops every motor) or at start-up. Such a pump was
        stopped part-way through a count (see _let_finish) and pours wrong amounts until its
        power is switched off and on."""
        return [i for i in self.indexes() if self.is_dispensing(i)[0] == 1]

    # ---------------------------------------------------------------- private

    def _at(self, i: int) -> Dispenser:
        for d in self.dispensers:
            if d.index == i:
                return d
        raise DriverError(f"no dispenser #{i + 1} (found {self.count()})")

    def _id(self, i: int) -> int:
        return self._at(i).id

    def _stop_quietly(self, indexes) -> None:
        """Stop pumps during error handling without hiding the original error."""
        for j in indexes:
            try:
                if not self.stop(j):
                    log.error("could not stop pump #%d", j + 1)
            except Exception:
                log.exception("could not stop pump #%d", j + 1)

    def _broadcast(self, body: bytes) -> bool:
        self.ser.reset_input_buffer()
        self.ser.reset_output_buffer()
        frame = p.encode(body)
        return self.ser.write(frame) == len(frame)

    def _send(self, i: int, body: bytes, tries: int | None = None, quiet: bool = False) -> bool:
        """Send to dispenser index i and wait for its ACK; up to `tries` times (default
        self.retries). Only for commands that are harmless to repeat - see _send_start."""
        return self._exchange(i, body, reply=False, tries=tries, quiet=quiet) is not None

    def _request(self, i: int, body: bytes, tries: int | None = None, quiet: bool = False,
                 ack_timeout: float | None = None, reply_timeout: float | None = None) -> bytes:
        """Send a query and return the dispenser's reply body (b"" if every try failed)."""
        return self._exchange(i, body, reply=True, tries=tries, quiet=quiet,
                              ack_timeout=ack_timeout, reply_timeout=reply_timeout) or b""

    def _exchange(self, i: int, body: bytes, reply: bool, tries: int | None, quiet: bool,
                  ack_timeout: float | None = None, reply_timeout: float | None = None) -> bytes | None:
        """One command (and its reply), retried. The router relays bit by bit and garbles a few
        percent of packets (seen 2026-12-12), so single failures are routine: each try's failure
        is logged at DEBUG, only running out of tries at ERROR. None if every try failed."""
        tries = tries or self.retries
        reason = ""
        for attempt in range(tries):
            if attempt:
                self.stats["retried"] += 1
            ok, reason, _rejected = self._send_once(i, body, ack_timeout)
            if ok and not reply:
                return b""
            if ok:
                if reply_timeout is not None:
                    self.ser.timeout = reply_timeout
                try:
                    ack, data = self._receive(quiet=True)
                finally:
                    self.ser.timeout = self.timeout
                if ack == p.ACK_OK:
                    return data
                reason = f"reply {p.ACK_NAMES[ack]}"
                self.stats[reason] += 1
            log.debug("dispenser #%d, packet type %d, try %d/%d: %s", i + 1, body[1], attempt + 1,
                      tries, reason)
        self.stats["failed"] += 1
        log.log(logging.DEBUG if quiet else logging.ERROR,
                "dispenser #%d: packet type %d failed %d time(s), last: %s", i + 1, body[1], tries, reason)
        return None

    def _send_start(self, i: int, body: bytes, can_ask: bool = True, min_seconds: float = 0.0) -> bool:
        """Send a command that starts the motor. Resent only when it surely didn't run: the
        dispenser said our packet arrived garbled, or (`can_ask`) it says it isn't dispensing
        while a burst that had arrived would still be going (`min_seconds`: the shortest it
        could last). If it says so later than that, the burst may have come and gone: it is not
        sent again and counts as sent - a few ml short is better than poured twice, or than
        giving up on the whole drink. With the short ACK wait that only happens to bursts under
        about 6 ticks, or when the question itself needed retries."""
        scale = getattr(self.ser, "time_scale", 1.0)
        reason = ""
        for attempt in range(self.retries):
            if attempt:
                self.stats["retried"] += 1
            sent = time.monotonic()
            ok, reason, rejected = self._send_once(i, body, START_ACK_TIMEOUT)
            if ok:
                return True
            if not rejected:
                if not can_ask:
                    break  # it may be running: don't risk running it twice
                dispensing, _ = self.is_dispensing(i)
                if dispensing == 1:
                    log.info("dispenser #%d: ACK lost (%s) but it is dispensing: command arrived", i + 1, reason)
                    return True
                if dispensing < 0:
                    break  # can't tell
                if (time.monotonic() - sent) * scale >= min_seconds:
                    self.stats["start unsure"] += 1
                    log.warning("dispenser #%d: ACK lost (%s) and too late to tell whether the burst ran: "
                                "not sent again", i + 1, reason)
                    return True
            log.debug("dispenser #%d, start command try %d/%d: %s", i + 1, attempt + 1, self.retries, reason)
        self.stats["failed"] += 1
        log.error("dispenser #%d: start command (packet type %d) failed, last: %s", i + 1, body[1], reason)
        return False

    def _send_once(self, i: int, body: bytes, ack_timeout: float | None = None) -> tuple[bool, str, bool]:
        """Send to dispenser index i and wait for its ACK: (ok, failure reason, rejected).
        `rejected`: the dispenser answered that our packet arrived garbled, so it ignored it."""
        self.stats["exchanges"] += 1
        self.router.select(self._at(i).port)
        self.ser.reset_input_buffer()
        self.ser.reset_output_buffer()
        frame = p.encode(body)
        if self.ser.write(frame) != len(frame):
            reason, rejected = "send timeout", False
        else:
            if ack_timeout is not None:
                self.ser.timeout = ack_timeout
            try:
                ch = self.ser.read(1)
            finally:
                self.ser.timeout = self.timeout
            if len(ch) < 1:
                reason, rejected = "no ACK", False
            elif ch[0] == p.ACK_OK:
                return True, "", False
            else:
                reason = f"ACK {p.ACK_NAMES.get(ch[0], 'invalid code')}"
                rejected = ch[0] in (p.ACK_CRC_FAIL, p.ACK_INVALID, p.ACK_INVALID_HEADER,
                                     p.ACK_HEADER_IN_PACKET)
        self.stats[reason] += 1
        return False, reason, rejected

    def _receive(self, quiet: bool = False) -> tuple[int, bytes]:
        """Read one packet from the selected dispenser and ACK it."""
        header = 0
        while header < 2:
            ch = self.ser.read(1)
            if len(ch) < 1:
                if not quiet:
                    log.error("receive: response timeout")
                return p.ACK_TIMEOUT, b""
            header = header + 1 if ch[0] == 0xFF else 0

        ack, body = p.decode(self.ser.read(p.RAW_PACKET_SIZE))
        if ack != p.ACK_OK and not quiet:
            log.error("receive: %s", p.ACK_NAMES[ack])
        if self.ser.write(bytes([ack])) != 1:
            return p.ACK_TIMEOUT, b""
        return ack, (body if ack == p.ACK_OK else b"")


def _u16(body: bytes, n: int) -> int:
    """The n-th 16-bit value of a reply packet's payload."""
    return int.from_bytes(body[2 + 2 * n: 4 + 2 * n], "little")


# ------------------------------------------------------------- a pour in progress

class Burst(NamedTuple):
    """One run of one pump: `ticks` at PWM duty `speed`, due `at` seconds after the pour starts."""
    at: float
    index: int
    ticks: int
    speed: int


class SlowDown(NamedTuple):
    """A pump started at full speed (a kick start) that goes down to `speed` at `at` seconds."""
    at: float
    index: int
    speed: int


class _Pour:
    """What Driver.pour_ml() keeps track of while the pumps run: the bursts still to send, the
    pumps on a burst now, and what has happened. Each round of pour_ml's loop calls
    slow_down_due(), start_due(), check_running() and sleep_until_due(), in that order.

    Times are "pump seconds" since the pour started (clock()): the same as real seconds on
    real hardware, shorter in tests, where the simulator runs its pumps faster."""

    def __init__(self, driver: Driver, bursts: list[Burst], timeout: float):
        self.driver = driver
        self.pending = list(bursts)           # not started yet, in start order
        self.running: set[int] = set()        # pumps on a burst now
        self.active: list[int] = []           # every pump started, to stop them all if something goes wrong
        self.slow_downs: list[SlowDown] = []  # kick-started pumps still to be slowed down
        self.slowed: set[int] = set()         # pumps sent a speed change: told to stop when their burst ends
        self.finished: dict[int, float] = {}  # when each pump stopped (its last burst)
        self.stalled: int | None = None       # the pump whose current sense tripped
        self.dead: int | None = None          # the pump that stopped answering
        self._silent_since: dict[int, float] = {}  # pumps whose status checks are failing: since when
        self._warned_silent: set[int] = set()
        # The simulator runs its pumps faster in tests; follow its clock (1 on real hardware).
        self.scale = getattr(driver.ser, "time_scale", 1.0)
        self.start = time.monotonic()
        self.deadline = self.start + timeout  # real time: time.monotonic()

    def clock(self) -> float:
        """Pump seconds since the pour started."""
        return (time.monotonic() - self.start) * self.scale

    def slow_down_due(self, now: float) -> None:
        """Slow the kick-started pumps whose kick is over (KICK_SECONDS after their start) down
        to the speed they were meant to run at."""
        for due in [s for s in self.slow_downs if s.at <= now]:
            self.slow_downs.remove(due)
            i = due.index
            # by the clock now, not `now`: the slow-downs before this one took time too
            if self.clock() - due.at > KICK_LATE:  # the burst may be over
                log.warning("dispenser #%d: too late to slow down; it runs at full speed", i + 1)
                continue
            if i in self.running:
                self.slowed.add(i)
                if not self.driver.set_motor_speed(i, due.speed):
                    log.warning("dispenser #%d: no ACK for slowing to speed %d; it may run on at "
                                "full speed", i + 1, due.speed)

    def start_due(self, now: float) -> None:
        """Send the bursts that are due. A pump's next burst waits for its last one to finish:
        the firmware ignores (but ACKs) a dispense while the motor is running."""
        driver = self.driver
        held: set[int] = set()  # pumps with a burst that must wait: their later bursts wait too
        for burst in list(self.pending):
            i = burst.index
            if i in self.running or i in held or burst.at > now:
                held.add(i)
                continue
            self.pending.remove(burst)
            if i not in self.active:
                self.active.append(i)  # before sending: the command may arrive even if its ACK is lost
                driver.set_motor_direction(i, p.MOTOR_DIRECTION_FORWARD)
            speed = burst.speed
            if speed < KICK_BELOW and burst.ticks < KICK_MIN_TICKS:
                speed = FULL_SPEED  # too short to kick-start and slow down in time
            kick = speed < KICK_BELOW
            if not driver.dispense_ticks(i, burst.ticks, FULL_SPEED if kick else speed):
                raise DriverError(f"dispense of {burst.ticks} ticks at speed {speed} on dispenser #{i + 1} failed")
            if kick:
                self.slow_downs.append(SlowDown(now + KICK_SECONDS, i, speed))  # pump seconds, like `now`
            self.running.add(i)
            held.add(i)
            time.sleep(0.01)

    def check_running(self) -> None:
        """Ask every running pump whether it is still dispensing, and note the ones that have
        finished their burst. Raises OverCurrentError if one has stalled. Changed from the old
        loop, which waited for one pump at a time: every running pump is checked each round, so
        a stall shows up at once."""
        for i in sorted(self.running):
            dispensing, over_current = self.driver.is_dispensing(i)
            if dispensing < 0 or over_current < 0:  # no answer: ask again next round
                self._note_silence(i)
                continue
            self._silent_since.pop(i, None)
            if over_current:
                self.stalled = i
                raise OverCurrentError(f"pump #{i + 1} stalled (over current)")
            if dispensing == 0:
                self.running.discard(i)
                self.finished[i] = round(self.clock(), 1)  # its last burst
                if i in self.slowed:
                    # A speed change that reached the pump just after its burst ended has
                    # started it again with no tick count (and it says "not dispensing").
                    self.slowed.discard(i)
                    self.driver._stop_quietly([i])

    def _note_silence(self, i: int) -> None:
        """A status check on pump i failed; say so once if they keep failing, and give up on
        the pour if that goes on: a broken pump would hold it up until its time ran out."""
        self._silent_since.setdefault(i, time.monotonic())
        quiet_for = time.monotonic() - self._silent_since[i]
        if quiet_for > STATUS_SILENCE_WARN and i not in self._warned_silent:
            self._warned_silent.add(i)
            log.warning("dispenser #%d hasn't answered status checks for %.1f s", i + 1, quiet_for)
        if quiet_for > STATUS_SILENCE_GIVE_UP:
            self.dead = i
            raise DriverError(f"pump #{i + 1} stopped answering while it was pouring")

    def sleep_until_due(self, now: float, poll: float) -> None:
        """Wait for the next burst or slow-down, at most `poll` real seconds (then the running
        pumps are asked again)."""
        if self.pending or self.running:
            due = min((x.at for x in [*self.pending, *self.slow_downs]), default=now + poll * self.scale)
            time.sleep(max(0.0, min(poll, (due - now) / self.scale)))


# ---------------------------------------------------------------- planning a pour

def pour_jobs(amounts: dict[int, float], always_fast: bool = False,
              ticks_per_ml: dict[int, float] | None = None, mixing: str = "off",
              max_speed: int = FULL_SPEED) -> dict[int, tuple[int, int]]:
    """{dispenser index: ml} -> {index: (ticks, PWM duty)}, leaving out amounts of 0. The duty is
    `max_speed`, or half speed for amounts under SLOW_DISPENSE_THRESHOLD (the old app's rule:
    not for "matched" pours, which pick their own speeds, nor with `always_fast`). Raises
    DriverError for an amount or a calibration that no pump should be given."""
    max_speed = max(MIN_SPEED, min(FULL_SPEED, int(max_speed)))
    ticks_per_ml = ticks_per_ml or {}
    for ml in amounts.values():
        if ml and not 0 < ml <= MAX_DISPENSE_ML:
            raise DriverError(f"refusing to pour {ml} ml (limit {MAX_DISPENSE_ML})")
    for i, per_ml in ticks_per_ml.items():
        if amounts.get(i) and not MIN_TICKS_PER_ML <= per_ml <= MAX_TICKS_PER_ML:
            raise DriverError(f"refusing {per_ml} ticks/ml on dispenser #{i + 1} "
                              f"({MIN_TICKS_PER_ML:g}-{MAX_TICKS_PER_ML:g})")
    jobs = {}
    for i, ml in amounts.items():
        if not ml:
            continue
        slow = mixing != "matched" and ml < SLOW_DISPENSE_THRESHOLD and not always_fast
        speed = min(HALF_SPEED if slow else FULL_SPEED, max_speed)
        jobs[i] = (int(ml * ticks_per_ml.get(i, TICKS_PER_ML)), speed)
    return jobs


def pour_schedule(jobs: dict[int, tuple[int, int]], mixing: str = "off", pulses: int = DEFAULT_PULSES,
                  ticks_per_second: float = DEFAULT_TICKS_PER_SECOND,
                  rates: dict[int, dict[int, float]] | None = None) -> list[Burst]:
    """Plan a pour: {index: (ticks, speed)} -> [(start second, index, ticks, speed)] in start order.
    "matched": the longest runs at its given speed (the cap); every other pump at the speed (from
    SPEED_CURVE, MIN_SPEED and up) that makes it finish at the same time - one that would need to
    go slower than MIN_SPEED runs at MIN_SPEED and starts late.
    "off": everything at once (the old app; the shortest pours finish first, so the top of the
    glass is the longest pour - usually the strong part). "together": each pour starts late so it
    ends with the longest. "pulsed": each shorter pour is split into up to `pulses` bursts of at
    least MIN_PULSE_TICKS, one at the start of each equal slice of the longest pour's run."""
    if mixing not in MIXING:
        raise DriverError(f"mixing must be one of {', '.join(MIXING)}, not {mixing!r}")
    full = max(float(ticks_per_second), 1.0)

    def rate(i: int, speed: int) -> float:
        """Ticks per second of pump i at this duty."""
        return pump_rate((rates or {}).get(i), speed, full)

    seconds = {i: ticks / rate(i, speed) for i, (ticks, speed) in jobs.items()}  # each pump's run
    longest = max(seconds.values(), default=0.0)
    if mixing == "matched":
        return _matched(jobs, longest, rate)
    plan = []
    for i, (ticks, speed) in jobs.items():
        if mixing == "together":
            plan.append(Burst(longest - seconds[i], i, ticks, speed))
            continue
        bursts = 1  # "off", and the longest pours of "pulsed": one burst from the start
        if mixing == "pulsed" and seconds[i] < longest * NEARLY_LONGEST:
            bursts = max(1, min(int(pulses), ticks // MIN_PULSE_TICKS))
        each = ticks // bursts
        remainder = ticks - each * bursts  # goes to the last burst
        plan.extend(Burst(k * longest / bursts, i, each + (remainder if k == bursts - 1 else 0), speed)
                    for k in range(bursts))
    return sorted(plan)


def _matched(jobs: dict[int, tuple[int, int]], longest: float, rate) -> list[Burst]:
    """pour_schedule for "matched": `rate(index, duty)` gives a pump's ticks per second."""
    plan = []
    for i, (ticks, cap) in jobs.items():
        needed_rate = ticks / longest if longest else 0.0
        # the slowest duty from MIN_SPEED up to the cap that keeps up (measured curves can be
        # lumpy: a pump may run as fast at 192 as at 255)
        speed = next((duty for duty in range(MIN_SPEED, cap + 1) if rate(i, duty) >= needed_rate), cap)
        speed = max(MIN_SPEED, min(cap, speed))
        plan.append(Burst(max(0.0, longest - ticks / rate(i, speed)), i, ticks, speed))
    return sorted(plan)


def speed_fraction(speed: int) -> float:
    """A PWM duty's pump speed as a fraction of full speed (SPEED_CURVE, linear in between;
    below the curve, in proportion - only for timing the old half-speed rule at low caps)."""
    lo_speed, lo_frac = SPEED_CURVE[0]
    if speed <= lo_speed:
        return max(speed, 1) / lo_speed * lo_frac
    for hi_speed, hi_frac in SPEED_CURVE[1:]:
        if speed <= hi_speed:
            return lo_frac + (hi_frac - lo_frac) * (speed - lo_speed) / (hi_speed - lo_speed)
        lo_speed, lo_frac = hi_speed, hi_frac
    return 1.0


def pump_rate(curve: dict[int, float] | None, speed: int, ticks_per_second: float) -> float:
    """Ticks per second at a PWM duty: from the pump's measured curve ({duty: ticks/s}, linear in
    between, in proportion below it, flat above it) if it has two points or more, else from
    SPEED_CURVE and `ticks_per_second` (full speed)."""
    points = sorted((int(duty), rate) for duty, rate in (curve or {}).items() if rate and rate > 0)
    if len(points) < 2:
        return max(ticks_per_second * speed_fraction(speed), 0.01)
    lo_speed, lo_rate = points[0]
    if speed <= lo_speed:
        return max(lo_rate * max(speed, 1) / lo_speed, 0.01)
    for hi_speed, hi_rate in points[1:]:
        if speed <= hi_speed:
            return lo_rate + (hi_rate - lo_rate) * (speed - lo_speed) / (hi_speed - lo_speed)
        lo_speed, lo_rate = hi_speed, hi_rate
    return lo_rate
