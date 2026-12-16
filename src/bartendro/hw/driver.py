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
# A start or speed command's ACK takes ~15 ms. Waiting the full timeout for a lost one meant
# asking "did it arrive?" 2 s later, after a short burst had come and gone (see _send_start).
START_ACK_TIMEOUT = 0.1
FASTEST_TICKS_PER_SECOND = 40  # no pump turns faster (26-29 measured dry): n ticks last at least n / this
RETRIES = 3  # tries per command: ~4% of exchanges with a reply fail on the 15-port router
RESUME_PING_TIMEOUT = 0.2  # s: an ACK takes a few ms; a dispenser in id mode never sends one
DISCOVERY_RETRIES = 5  # the old code retried forever on garbled id replies


class DriverError(Exception):
    pass


class OverCurrentError(DriverError):
    """A pump stalled (current sense tripped)."""


@dataclass
class Dispenser:
    index: int  # 0-based, order found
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
        self.dispensers: list[Dispenser] = []
        self.version = DISPENSER_DEFAULT_VERSION
        self.startup_log: list[str] = []
        self.id_conflicts: list[tuple[int, list[int]]] = []  # (id, ports)

    # ------------------------------------------------------------------ setup

    def count(self) -> int:
        return len(self.dispensers)

    def _log_startup(self, txt: str) -> None:
        log.info(txt)
        self.startup_log.append(txt)

    def discover(self) -> list[Dispenser]:
        """Reset the router and find the dispensers on every port."""
        self.startup_log = []
        self.dispensers = []
        self.id_conflicts = []
        self.set_status_color(0, 0, 1)
        self.router.reset()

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
                    d = Dispenser(index=len(self.dispensers), port=port, id=data[0])
                    self.dispensers.append(d)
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

        self._handle_id_conflicts()

        if self.dispensers:
            for i, d in enumerate(self.dispensers):
                v = self.get_version(i)
                d.version = max(DISPENSER_DEFAULT_VERSION, v)
            self._set_version()
            log.info("dispenser firmware: %s", ", ".join(f"#{i + 1} v{d.version}"
                                                         for i, d in enumerate(self.dispensers)))
            self.led_idle()
        if self.state is not None:
            self.state.update(dispensers=[[d.port, d.id, d.version] for d in self.dispensers],
                              version=self.version)
        return self.dispensers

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
        self.dispensers = found
        self.ser.timeout = RESUME_PING_TIMEOUT
        try:
            # quiet: a dispenser that restarted (id mode) or was unplugged is expected here
            ok = all(self._send(i, p.body32(d.id, p.PING, 0), quiet=True) for i, d in enumerate(found))
        finally:
            self.ser.timeout = self.timeout
        if not ok:
            self.dispensers = []
            return False
        self._set_version()
        self._log_startup(f"reusing {len(found)} dispenser(s) from the last discovery: "
                          + ", ".join(f"port {d.port} id {d.id:02X}" for d in found))
        return True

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
        self.dispensers = [d for d in self.dispensers if d.id not in dups]
        for i, d in enumerate(self.dispensers):
            d.index = i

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

    def get_liquid_level(self, i: int) -> int:
        body = self._request(i, p.body8(self._id(i), p.LIQUID_LEVEL, 0))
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
        body = self._request(i, p.body8(self._id(i), p.GET_VERSION, 0), reply_timeout=0.1, quiet=True)
        return _u16(body, 0) if body else -1

    def comm_test(self) -> bool:
        self.router.sync(False)
        return self._send(0, p.body8(self._id(0), p.COMM_TEST, 0), tries=1)

    def pattern_define(self, i: int, pattern: int) -> bool:
        return self._send(i, p.body8(self._id(i), p.PATTERN_DEFINE, pattern))

    def pattern_add_segment(self, i: int, red: int, green: int, blue: int, steps: int) -> bool:
        # not repeated: a segment that arrived twice would be added twice
        return self._send(i, p.body8(self._id(i), p.PATTERN_ADD_SEGMENT, red, green, blue, steps), tries=1)

    def pattern_finish(self, i: int) -> bool:
        return self._send(i, p.body8(self._id(i), p.PATTERN_FINISH, 0))

    # LEDs: broadcast with the sync line low, then raise it so all start together.
    def _led(self, ptype: int, resync: bool = True) -> bool:
        self.router.sync(False)
        # Broadcasts get no ACK: send twice, as ~1% of packets reach the dispensers garbled.
        ok = self._broadcast(p.body8(p.DEST_BROADCAST, ptype, 0))
        time.sleep(0.005)
        ok = self._broadcast(p.body8(p.DEST_BROADCAST, ptype, 0)) and ok
        if resync:
            time.sleep(0.01)
            self.router.sync(True)
        return ok

    def led_off(self) -> bool:
        return self._led(p.LED_OFF, resync=False)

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
        measure_speeds). `max_speed` caps every pump's PWM duty (less splashing)."""
        max_speed = max(MIN_SPEED, min(FULL_SPEED, int(max_speed)))
        for ml in amounts.values():
            if ml and not 0 < ml <= MAX_DISPENSE_ML:
                raise DriverError(f"refusing to pour {ml} ml (limit {MAX_DISPENSE_ML})")
        for i, per_ml in (ticks_per_ml or {}).items():
            if amounts.get(i) and not MIN_TICKS_PER_ML <= per_ml <= MAX_TICKS_PER_ML:
                raise DriverError(f"refusing {per_ml} ticks/ml on dispenser #{i + 1} "
                                  f"({MIN_TICKS_PER_ML:g}-{MAX_TICKS_PER_ML:g})")
        jobs = {}
        for i, ml in amounts.items():
            if ml:
                slow = mixing != "matched" and ml < SLOW_DISPENSE_THRESHOLD and not always_fast
                speed = min(HALF_SPEED if slow else FULL_SPEED, max_speed)
                jobs[i] = (int(ml * (ticks_per_ml or {}).get(i, TICKS_PER_ML)), speed)
        pending = pour_schedule(jobs, mixing, pulses, ticks_per_second, rates)
        kicks: list[tuple[float, int, int]] = []  # (when, index, speed): drop from the kick start
        kicked: set[int] = set()  # pumps sent a speed change: stopped explicitly at the end
        finished: dict[int, float] = {}  # pump seconds after the start when each one stopped
        silent: dict[int, float] = {}  # since when a pump's status checks have failed
        warned: set[int] = set()
        # The simulator runs its pumps faster in tests; follow its clock (1 on real hardware).
        scale = getattr(self.ser, "time_scale", 1.0)

        active: list[int] = []  # every pump started, to stop them all if something goes wrong
        running: set[int] = set()
        stalled = None
        try:
            start = time.monotonic()
            deadline = start + timeout
            while pending or running:
                if time.monotonic() > deadline:
                    raise DriverError("pour did not finish in time; pumps stopped")
                now = (time.monotonic() - start) * scale
                for kick in [k for k in kicks if k[0] <= now]:
                    kicks.remove(kick)
                    at, i, speed = kick
                    # by the clock now, not `now`: the slow-downs before this one took time too
                    if (time.monotonic() - start) * scale - at > KICK_LATE:  # the burst may be over
                        log.warning("dispenser #%d: too late to slow down; it runs at full speed", i + 1)
                        continue
                    if i in running:
                        kicked.add(i)
                        if not self.set_motor_speed(i, speed):
                            log.warning("dispenser #%d: no ACK for slowing to speed %d; it may run on at "
                                        "full speed", i + 1, speed)
                # Send the bursts that are due. A pump's next burst waits for its last one to
                # finish: the firmware ignores (but ACKs) a dispense while the motor is running.
                waiting: set[int] = set()
                for burst in list(pending):
                    at, i, ticks, speed = burst
                    if i in running or i in waiting or at > now:
                        waiting.add(i)
                        continue
                    pending.remove(burst)
                    if i not in active:
                        active.append(i)  # before sending: the command may arrive even if its ACK is lost
                        self.set_motor_direction(i, p.MOTOR_DIRECTION_FORWARD)
                    if speed < KICK_BELOW and ticks < KICK_MIN_TICKS:
                        speed = FULL_SPEED
                    kick = speed < KICK_BELOW
                    if not self.dispense_ticks(i, ticks, FULL_SPEED if kick else speed):
                        raise DriverError(f"dispense of {ticks} ticks at speed {speed} on dispenser #{i + 1} failed")
                    if kick:
                        kicks.append((now + KICK_SECONDS, i, speed))  # pump seconds, like `now`
                    running.add(i)
                    waiting.add(i)
                    time.sleep(0.01)
                # Changed from the old loop, which waited for one pump at a time: every running
                # pump is checked each round, so a stall shows up at once.
                for i in sorted(running):
                    dispensing, over_current = self.is_dispensing(i)
                    if dispensing < 0 or over_current < 0:
                        silent.setdefault(i, time.monotonic())
                        quiet_for = time.monotonic() - silent[i]
                        if quiet_for > STATUS_SILENCE_WARN and i not in warned:
                            warned.add(i)
                            log.warning("dispenser #%d hasn't answered status checks for %.1f s", i + 1,
                                        quiet_for)
                        continue
                    silent.pop(i, None)
                    if over_current:
                        stalled = i
                        raise OverCurrentError(f"pump #{i + 1} stalled (over current)")
                    if dispensing == 0:
                        running.discard(i)
                        finished[i] = round((time.monotonic() - start) * scale, 1)  # its last burst
                        if i in kicked:
                            # A speed change that reached the pump just after its burst ended has
                            # started it again with no tick count (and it says "not dispensing").
                            kicked.discard(i)
                            self._stop_quietly([i])
                if pending or running:
                    due = min((at for at, *_ in pending + kicks), default=now + poll * scale)
                    time.sleep(max(0.0, min(poll, (due - now) / scale)))
        except BaseException as e:
            # The pour is cut short: nothing more is started. The pumps already running finish
            # their bursts first, as in the old app (see _let_finish for why they can't just be
            # stopped), unless we're out of time or being interrupted. Then every pump we
            # started is told to stop; the stalled one has stopped itself and ignores commands
            # until reset.
            others = [j for j in active if j != stalled]
            if isinstance(e, Exception):
                self._let_finish(others, deadline)
            self._stop_quietly(others)
            raise
        return finished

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
        counts they are on; return the ones that didn't. Asks each at least once."""
        waiting = set(indexes)
        try:
            while waiting:
                for i in sorted(waiting):
                    dispensing, over_current = self.is_dispensing(i)
                    if dispensing == 0 or over_current == 1:
                        waiting.discard(i)
                if not waiting or time.monotonic() >= deadline:
                    break
                time.sleep(0.1)
        except Exception:
            log.exception("could not wait for the running pumps to finish")
        return sorted(waiting)

    def stuck(self) -> list[int]:
        """Indexes of the dispensers that say they are dispensing. Ask when nothing should be:
        after a discovery (the router's reset stops every motor) or at start-up. Such a pump was
        stopped part-way through a count (see _let_finish) and pours wrong amounts until its
        power is switched off and on."""
        return [i for i in range(self.count()) if self.is_dispensing(i)[0] == 1]

    # ---------------------------------------------------------------- private

    def _id(self, i: int) -> int:
        try:
            return self.dispensers[i].id
        except IndexError:
            raise DriverError(f"no dispenser #{i + 1} (found {self.count()})") from None

    def measure_speeds(self, indexes: list[int], speeds: tuple[int, ...] = CAL_SPEEDS,
                       seconds: float = CAL_STEP_SECONDS, stagger: float = 0.05) -> dict[int, dict[int, float]]:
        """Time every pump in `indexes` at each PWM duty in `speeds` (all pumps at once, one speed
        after another; each runs about `seconds`): {index: {duty: ticks per second}}. A duty a
        pump didn't finish (stalled, or a slow-down that came too late) is left out. Runs below
        full speed start with a kick, like pours; the kick's ticks are estimated from the pump's
        full-speed rate and left out of the timing. Raises OverCurrentError on a stall."""
        scale = getattr(self.ser, "time_scale", 1.0)
        found: dict[int, dict[int, float]] = {i: {} for i in indexes}
        deadline = time.monotonic()
        try:
            for speed in speeds:
                kick = speed < FULL_SPEED
                started: dict[int, float] = {}
                ticks: dict[int, int] = {}
                for i in indexes:
                    rate = found[i].get(FULL_SPEED, DEFAULT_TICKS_PER_SECOND) * speed_fraction(speed)
                    ticks[i] = max(KICK_MIN_TICKS, round(rate * seconds))
                    self.set_motor_direction(i, p.MOTOR_DIRECTION_FORWARD)
                    if self.dispense_ticks(i, ticks[i], FULL_SPEED if kick else speed):
                        started[i] = time.monotonic()
                    time.sleep(stagger)
                running = dict(started)
                deadline = time.monotonic() + (seconds * 4 + 5) / scale
                if kick:
                    for i, t in started.items():
                        time.sleep(max(0.0, t + KICK_SECONDS / scale - time.monotonic()))
                        if (time.monotonic() - t) * scale > KICK_SECONDS + KICK_LATE or not self.set_motor_speed(i, speed):
                            running.pop(i)  # ran (or may run) at full speed: no measurement
                seen: dict[int, float] = {}  # last time each was still running
                waiting = set(started)
                while waiting and time.monotonic() < deadline:
                    for i in sorted(waiting):
                        asked = time.monotonic()
                        dispensing, over = self.is_dispensing(i)
                        if over == 1:
                            raise OverCurrentError(f"pump #{i + 1} stalled (over current) at speed {speed}")
                        if dispensing == 1:
                            seen[i] = asked
                        elif dispensing == 0:
                            waiting.discard(i)
                            if kick:
                                self._stop_quietly([i])  # in case its slow-down came after the burst
                            if i in running:
                                end = (seen.get(i, asked) + asked) / 2  # between the last two polls
                                secs = (end - running[i]) * scale
                                done = ticks[i]
                                if kick:
                                    full = found[i].get(FULL_SPEED, DEFAULT_TICKS_PER_SECOND)
                                    done -= full * KICK_SECONDS
                                    secs -= KICK_SECONDS
                                if secs > 0 and done > 0:
                                    found[i][speed] = round(done / secs, 1)
                    time.sleep(0.02)
                if waiting:
                    # Too slow at this speed (or its tick sensor is dead). Stopping it would leave
                    # it part-way through its count (_let_finish): run the count off at full speed.
                    for i in sorted(waiting):
                        log.warning("pump #%d didn't finish %d ticks at speed %d in time", i + 1, ticks[i], speed)
                        self.start(i)
                    left = self._let_finish(waiting, time.monotonic() + (seconds + 5) / scale)
                    self._stop_quietly(sorted(waiting))
                    if left:
                        raise DriverError("pump " + ", ".join(f"#{i + 1}" for i in left)
                                          + " didn't finish its run: it turns too slowly or doesn't count")
        except Exception:
            self._let_finish(indexes, deadline)  # a stall: the others finish the step they are on
            raise
        finally:
            self._stop_quietly(indexes)
        return found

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
        self.router.select(self.dispensers[i].port)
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
    return int.from_bytes(body[2 + 2 * n: 4 + 2 * n], "little")


def pour_schedule(jobs: dict[int, tuple[int, int]], mixing: str = "off", pulses: int = DEFAULT_PULSES,
                  ticks_per_second: float = DEFAULT_TICKS_PER_SECOND,
                  rates: dict[int, dict[int, float]] | None = None) -> list[tuple[float, int, int, int]]:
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
    rate = lambda i, speed: pump_rate((rates or {}).get(i), speed, full)
    seconds = {i: ticks / rate(i, speed) for i, (ticks, speed) in jobs.items()}
    longest = max(seconds.values(), default=0.0)
    if mixing == "matched":
        return _matched(jobs, longest, rate)
    plan = []
    for i, (ticks, speed) in jobs.items():
        if mixing == "together":
            plan.append((longest - seconds[i], i, ticks, speed))
            continue
        n = 1
        if mixing == "pulsed" and seconds[i] < longest * NEARLY_LONGEST:
            n = max(1, min(int(pulses), ticks // MIN_PULSE_TICKS))
        each = ticks // n  # the last burst also takes the remainder
        plan.extend((k * longest / n, i, each + (ticks - each * n if k == n - 1 else 0), speed)
                    for k in range(n))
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
    points = sorted((int(d), r) for d, r in (curve or {}).items() if r and r > 0)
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


def _matched(jobs: dict[int, tuple[int, int]], longest: float, rate) -> list[tuple[float, int, int, int]]:
    plan = []
    for i, (ticks, cap) in jobs.items():
        need = ticks / longest if longest else 0.0
        # the slowest duty from MIN_SPEED up to the cap that keeps up (measured curves can be
        # lumpy: a pump may run as fast at 192 as at 255)
        speed = next((d for d in range(MIN_SPEED, cap + 1) if rate(i, d) >= need), cap)
        speed = max(MIN_SPEED, min(cap, speed))
        plan.append((max(0.0, longest - ticks / rate(i, speed)), i, ticks, speed))
    return sorted(plan)
