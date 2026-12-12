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
FULL_SPEED = 255
HALF_SPEED = 166
SLOW_DISPENSE_THRESHOLD = 20  # ml: smaller amounts are poured at half speed
MAX_DISPENSE_ML = 1000

# Mixing (new): spreading the shorter pours over the longest one. See pour_schedule().
MIXING = ("pulsed", "together", "off")
DEFAULT_PULSES = 6
DEFAULT_TICKS_PER_SECOND = 40  # pump speed at full speed: a guess until measured on a real bot
MIN_PULSE_TICKS = 6  # ~2 ml: smaller bursts aren't worth a stop and start
NEARLY_LONGEST = 0.9  # pours at least this long (vs the longest) run in one go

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
                elif len(data) > 1:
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
            v = self.get_version(0)
            if v < 0:
                self.version = DISPENSER_DEFAULT_VERSION
            else:
                self.version = v
                if self.status_led:
                    self.status_led.swap_blue_green()
            log.info("dispenser firmware version %d (checked dispenser #1 only)", self.version)
            self.led_idle()
        if self.state is not None:
            self.state.update(dispensers=[[d.port, d.id] for d in self.dispensers],
                              version=self.version)
        return self.dispensers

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
            found = [Dispenser(index=i, port=int(port), id=int(did))
                     for i, (port, did) in enumerate(known or [])]
        except (TypeError, ValueError):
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
        if isinstance(version, int) and version > DISPENSER_DEFAULT_VERSION:
            self.version = version
            if self.status_led:
                self.status_led.swap_blue_green()
        else:
            self.version = DISPENSER_DEFAULT_VERSION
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

    def set_motor_direction(self, i: int, direction: int) -> bool:
        return self._send(i, p.body8(self._id(i), p.SET_MOTOR_DIRECTION, direction))

    def dispense_time(self, i: int, ms: int) -> bool:
        """Run the motor for `ms`. The firmware runs it in a busy loop and answers nothing until
        it's done, so we can't ask whether a command with a lost ACK arrived: resent only when
        the dispenser said it got our packet garbled (and so ignored it)."""
        return self._send_start(i, p.body32(self._id(i), p.TIME_DISPENSE, ms), can_ask=False)

    def dispense_ticks(self, i: int, ticks: int, speed: int = FULL_SPEED) -> bool:
        """The firmware ignores a dispense while its motor runs, so after a lost ACK we ask:
        running means it arrived; stopped means resend (a burst too short to still be running
        by then would be poured twice - bursts are >= MIN_PULSE_TICKS, well over that)."""
        return self._send_start(i, p.body16(self._id(i), p.TICK_SPEED_DISPENSE, ticks, speed))

    def is_dispensing(self, i: int) -> tuple[int, int]:
        """(dispensing, over_current); (-1, -1) if every try failed (motor noise, garbled relay):
        callers poll again."""
        body = self._request(i, p.body8(self._id(i), p.IS_DISPENSING, 0), ack_timeout=0.1)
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
                ticks_per_second: float = DEFAULT_TICKS_PER_SECOND) -> None:
        """Pour {dispenser index: ml} and wait until all pumps stop.
        Speeds as in mixer._dispense_recipe: amounts under 20 ml go at half speed.
        `ticks_per_ml` overrides the calibration per dispenser index (default TICKS_PER_ML).
        `mixing` (new; the old app always started every pump at once, "off"): "together" starts
        the shorter pours late so every pump finishes with the longest one; "pulsed" splits them
        into up to `pulses` bursts spread over the longest one's run, so the glass fills in
        proportion. Timing uses `ticks_per_second`, the pumps' speed at full speed."""
        for ml in amounts.values():
            if ml and not 0 < ml <= MAX_DISPENSE_ML:
                raise DriverError(f"refusing to pour {ml} ml (limit {MAX_DISPENSE_ML})")
        jobs = {}
        for i, ml in amounts.items():
            if ml:
                speed = HALF_SPEED if ml < SLOW_DISPENSE_THRESHOLD and not always_fast else FULL_SPEED
                jobs[i] = (int(ml * (ticks_per_ml or {}).get(i, TICKS_PER_ML)), speed)
        pending = pour_schedule(jobs, mixing, pulses, ticks_per_second)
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
                    if not self.dispense_ticks(i, ticks, speed):
                        raise DriverError(f"dispense of {ticks} ticks at speed {speed} on dispenser #{i + 1} failed")
                    running.add(i)
                    waiting.add(i)
                    time.sleep(0.01)
                # Changed from the old loop, which waited for one pump at a time: every running
                # pump is checked each round, so a stall shows up at once.
                for i in sorted(running):
                    dispensing, over_current = self.is_dispensing(i)
                    if dispensing < 0 or over_current < 0:
                        log.warning("is_dispensing on #%d failed (motor noise?), retrying", i + 1)
                        continue
                    if over_current:
                        stalled = i
                        raise OverCurrentError(f"pump #{i + 1} stalled (over current); other pumps stopped")
                    if dispensing == 0:
                        running.discard(i)
                if pending or running:
                    due = min((at for at, *_ in pending), default=now + poll * scale)
                    time.sleep(max(0.0, min(poll, (due - now) / scale)))
        except BaseException:
            # Changed from mixer._dispense_recipe, which left the other pumps running when one
            # stalled or a dispense command failed. Stop every pump we started; the stalled one
            # has already stopped itself and ignores commands until reset.
            self._stop_quietly(j for j in active if j != stalled)
            raise

    # ---------------------------------------------------------------- private

    def _id(self, i: int) -> int:
        try:
            return self.dispensers[i].id
        except IndexError:
            raise DriverError(f"no dispenser #{i + 1} (found {self.count()})") from None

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

    def _send_start(self, i: int, body: bytes, can_ask: bool = True) -> bool:
        """Send a command that starts the motor. Resent only when it surely didn't run: the
        dispenser said our packet arrived garbled, or (`can_ask`) it says its motor isn't running."""
        reason = ""
        for attempt in range(self.retries):
            if attempt:
                self.stats["retried"] += 1
            ok, reason, rejected = self._send_once(i, body)
            if ok:
                return True
            if not rejected:
                if not can_ask:
                    break  # it may be running: don't risk running it twice
                dispensing, _ = self.is_dispensing(i)
                if dispensing == 1:
                    log.info("dispenser #%d: ACK lost (%s) but the motor runs: command arrived", i + 1, reason)
                    return True
                if dispensing < 0:
                    break  # can't tell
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
                  ticks_per_second: float = DEFAULT_TICKS_PER_SECOND) -> list[tuple[float, int, int, int]]:
    """Plan a pour: {index: (ticks, speed)} -> [(start second, index, ticks, speed)] in start order.
    "off": everything at once (the old app; the shortest pours finish first, so the top of the
    glass is the longest pour - usually the strong part). "together": each pour starts late so it
    ends with the longest. "pulsed": each shorter pour is split into up to `pulses` bursts of at
    least MIN_PULSE_TICKS, one at the start of each equal slice of the longest pour's run."""
    if mixing not in MIXING:
        raise DriverError(f"mixing must be one of {', '.join(MIXING)}, not {mixing!r}")
    rate = max(float(ticks_per_second), 1.0)
    seconds = {i: ticks / (rate * speed / FULL_SPEED) for i, (ticks, speed) in jobs.items()}
    longest = max(seconds.values(), default=0.0)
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
