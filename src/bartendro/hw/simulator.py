"""A software model of the router + dispensers, speaking the real wire protocol.

The real Driver code runs against it, so discovery, packets, CRCs and pours are exercised
without a bot. Rewritten 2026-12-15 from the firmware source, function by function, after a
code review found the earlier model differed from the firmware exactly where the driver was
wrong (a stopped pump, a reset, a speed change on an idle pump, replies that take time).
Comments name the firmware function they follow (firmware/dispenser/dispenser.c unless said).
When the simulator and the firmware disagree, the firmware is right: fix the simulator.

What is modelled:
- every dispenser hears what the Pi sends; only the one on the router's selected port is heard;
- the id phase, packet framing and ACK / NAK codes of common/serial.c, byte by byte (each ACK
  is sent twice; a reply packet waits for one byte back from the Pi);
- 7-bit packing and CRC redone here from common/pack7.c, not shared with protocol.py, so the
  two check each other;
- the motor state: PWM duty, direction, tick counter, tick target and the "dispensing" flag are
  separate things, as in the firmware (see SimDispenser);
- timed runs block the dispenser (it hears nothing until they end);
- current sense, liquid level (measured only on request), saved tick count, the button;
- what the router's reset line does and does not clear;
- time on the wire: 9600 baud, reads that wait for their timeout, the router's pauses.

Not modelled: the debug text interface's commands (it only echoes), custom LED patterns (ACKed,
not stored), LED animation needing the sync line, the board-revision check, a second router
reset arriving while the router is still busy with the first (hw/router.py prevents it on real
hardware), motor inertia (a pump stops and starts instantly), garbled bytes (tests inject those).
"""

from __future__ import annotations

import collections
import functools
import threading
import time

from . import protocol as p  # packet numbers and ACK codes only
from .router import RESET_PULSE_WAIT

# Pump speed (ticks per second) by PWM duty, as a fraction of full speed: measured dry on two
# pumps, 2026-12-12 (26-29 ticks/s at 255; at 112 a pump barely turns, at 96 and below not at all).
TICKS_PER_SECOND = 27.0
DUTY_CURVE = ((96, 0.0), (112, 0.2), (128, 0.38), (160, 0.55), (192, 0.66), (255, 1.0))
BYTE_SECONDS = 10 / p.BAUD_RATE  # one byte on the wire at 9600 baud, 8N1
SELECT_SECONDS = 0.01  # hw/router.py pauses this long after selecting a port

TICKS_SAVE_THRESHOLD = 1000
DEFAULT_LIQUID_LOW_THRESHOLD = 140
DEFAULT_LIQUID_OUT_THRESHOLD = 90
LED_NAMES = {p.LED_OFF: "off", p.LED_IDLE: "idle", p.LED_DISPENSE: "dispense",
             p.LED_DRINK_DONE: "done", p.LED_CLEAN: "clean"}


def _crc16(data: bytes) -> int:
    """avr-libc _crc16_update over `data`."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def _pack7(data: bytes) -> bytes:
    """common/pack7.c pack_7bit (uint16_t buffer, uint8_t output)."""
    buffer = bitcount = i = 0
    out = bytearray()
    while True:
        if bitcount < 7:
            buffer = ((buffer << 8) | data[i]) & 0xFFFF
            i += 1
            bitcount += 8
        out.append((buffer >> (bitcount - 7)) & 0xFF)
        buffer &= (1 << (bitcount - 7)) - 1
        bitcount -= 7
        if i == len(data):
            break
    out.append((buffer << (7 - bitcount)) & 0xFF)
    return bytes(out)


def _unpack7(data: bytes) -> bytes:
    """common/pack7.c unpack_7bit."""
    buffer = bitcount = i = 0
    out = bytearray()
    while True:
        if bitcount < 8:
            buffer = ((buffer << 7) | data[i]) & 0xFFFF
            i += 1
            bitcount += 7
        if bitcount >= 8:
            out.append((buffer >> (bitcount - 8)) & 0xFF)
            buffer &= (1 << (bitcount - 8)) - 1
            bitcount -= 8
        if i == len(data):
            break
    return bytes(out)


def duty_fraction(duty: int) -> float:
    """Pump speed at a PWM duty as a fraction of full speed (DUTY_CURVE, linear in between)."""
    lo_duty, lo = DUTY_CURVE[0]
    if duty <= lo_duty:
        return 0.0
    for hi_duty, hi in DUTY_CURVE[1:]:
        if duty <= hi_duty:
            return lo + (hi - lo) * (duty - lo_duty) / (hi_duty - lo_duty)
        lo_duty, lo = hi_duty, hi
    return 1.0


def _locked(method):
    """Run a SimDispenser method with the dispenser's lock held. Two threads use a dispenser:
    the one pouring (hear) and the sim page's (snapshot, jam). Each first brings the tick
    counter up to now; both doing that at once would count the same ticks twice."""
    @functools.wraps(method)
    def wrapper(self, *args, **kw):
        with self._lock:
            return method(self, *args, **kw)
    return wrapper


class SimDispenser:
    """One dispenser board. The firmware's motor state, which the driver has to live with:

    - `duty` (OCR0A / OCR0B) is all set_motor_speed() changes. Speed 0 stops the motor and
      nothing else.
    - `dispensing` (g_is_dispensing) and the tick target are set by a tick dispense and cleared
      only when the tick counter reaches the target, or by a stall of this pump. While set, a new
      tick dispense is ACKed and ignored. A stop command and the router's reset leave them set.
    - A speed command on an idle pump runs the motor with no target: it runs until told to stop,
      and is_dispensing says "no" all the while.
    - The router's reset line is not a restart of the chip: it clears the stall flag, puts the
      direction back to forward, stops the motor and goes back to the id phase. RAM is kept.
      Only switching the power off and on (power_cycle) starts from scratch.

    `level` is what the liquid sensor reads right now; the firmware only looks at it when told
    to (and once at power-on). `low_threshold` / `out_threshold` are the EEPROM values (None =
    never programmed: the firmware then reports its defaults, 140 / 90).
    """

    def __init__(self, dispenser_id: int, level: int = 200, version: int = 3,
                 ticks_per_second: float = TICKS_PER_SECOND,
                 low_threshold: int | None = 120, out_threshold: int | None = 75):
        self.id = dispenser_id
        self.version = version
        self.ticks_per_second = ticks_per_second  # this pump at full speed
        self.level = level
        self.low_threshold = low_threshold
        self.out_threshold = out_threshold
        self.eeprom_ticks = 0  # ee_run_time_ticks
        self.total_ticks = 0.0  # every tick this pump ever turned (not in the firmware)
        self.bus: SimBus | None = None  # set by the SimBus it is plugged into
        self._jammed = False
        self._lock = threading.RLock()  # see _locked; re-entrant: locked methods call each other
        self._t = time.monotonic()
        self._power_on()

    @property
    def _scale(self) -> float:
        return (self.bus or SimBus).time_scale

    # ------------------------------------------------------------ power and reset

    @_locked
    def power_cycle(self) -> None:
        """Power off and on: RAM starts from scratch (main(), before its loop)."""
        self._advance()
        self._power_on()

    def _power_on(self) -> None:
        self.g_ticks = 0.0
        self.target = 0.0  # g_dispense_target_ticks; 0 = none
        self.dispensing = False  # g_is_dispensing
        self.cs_enabled = True  # g_current_sense_enabled
        self.duty = 0
        self.drive_direction = p.MOTOR_DIRECTION_FORWARD  # which PWM output is driven
        self.led = "off"
        self.measured_level = self.level  # update_liquid_level() at start-up
        self._packet_dest: int | None = None  # dest of the packet_t in main(): starts as garbage
        self._run_from = 0.0  # for the sim page: where the current / last run started
        self._run_target: int | None = None
        self._restart()

    @_locked
    def reset_line(self) -> None:
        """The router pulsed the reset line (INT0 sets g_reset): every waiting loop ends and
        main()'s loop starts over. It clears what that loop's first lines clear, no more."""
        self._advance()
        if self.mode == "dead":
            return  # address_exchange() with a bad id: for(;;) with no reset check
        text = self.mode == "text"  # text_interface() never returns: it restarts itself
        self._restart()
        if text:
            self.mode = "text"

    def _restart(self) -> None:
        self.over_current = False  # g_current_sense_detected
        self.direction = p.MOTOR_DIRECTION_FORWARD  # g_motor_direction
        self._stop_motor()
        self._busy_until: float | None = None  # a timed run in progress (real time)
        self._uart = bytearray()  # bytes that arrived during a timed run (the UART keeps two)
        self._header = 0
        self._data: bytearray | None = None
        self._await_ack = False
        self._bangs = 0
        self.id_conflict = False
        # address_exchange(): an unprogrammed id stops the dispenser for good (red LED)
        self.mode = "dead" if self.id in (0, 255) else "id"

    # ------------------------------------------------------------------ the motor

    @property
    def turning(self) -> bool:
        """Whether the pump is really turning (driven, and not jammed)."""
        self._advance()
        return self._rate() > 0

    @property
    def poured_ticks(self) -> int:
        """Whole ticks this pump has turned since it was made, in either direction."""
        self._advance()
        return int(self.total_ticks + 1e-6)

    @property
    def jammed(self) -> bool:
        return self._jammed

    @jammed.setter
    @_locked
    def jammed(self, value: bool) -> None:
        """A blocked tube: the motor draws stall current whenever it is driven."""
        self._advance()
        self._jammed = bool(value)
        self._check_current()

    def stall(self) -> None:
        """Jam the pump (kept for the sim page; same as `jammed = True`)."""
        self.jammed = True

    @_locked
    def press_button(self, down: bool = True) -> None:
        """The button on the dispenser (idle(): full speed while held). It only works while
        the firmware is waiting for a packet."""
        self._advance()
        if self.mode == "packet" and self._busy_until is None:
            self._set_motor_speed(255 if down else 0, 1)
            self._idle()

    def _rate(self) -> float:
        """Ticks per second of pump time right now."""
        if not self.duty or self._jammed:
            return 0.0
        return self.ticks_per_second * duty_fraction(self.duty)

    @_locked
    def _advance(self) -> None:
        """Bring the tick counter up to now, stopping where the firmware's interrupts would."""
        now = time.monotonic()
        scale = self._scale
        t = self._t
        while t < now:
            rate = self._rate()
            hit = t + (self.target - self.g_ticks) / (rate * scale) if rate and self.target > 0 else None
            end = self._busy_until
            nxt = min(x for x in (now, hit, end) if x is not None)
            turned = rate * (nxt - t) * scale
            self.g_ticks += turned
            self.total_ticks += turned
            t = nxt
            if hit is not None and hit <= nxt:  # check_dispense_complete_isr()
                self.total_ticks += self.target - self.g_ticks  # land exactly on the target
                self.g_ticks = self.target
                self.target = 0.0
                self.dispensing = False
                self._stop_motor()
            elif end is not None and end <= nxt:  # run_motor_timed() returns
                self._busy_until = None
                self._stop_motor()
        self._t = now

    def _idle(self) -> None:
        """idle() -> flush_saved_tick_count(0): move a big tick count to the EEPROM."""
        if not self.dispensing and self.g_ticks > TICKS_SAVE_THRESHOLD:
            self.eeprom_ticks += int(self.g_ticks)
            self.g_ticks = 0.0

    def _stop_motor(self) -> None:  # stop_motor()
        self.duty = 0

    def _set_motor_speed(self, speed: int, use_current_sense: int) -> None:  # set_motor_speed()
        if speed and not self.duty and not self.dispensing:
            self._run_from, self._run_target = self.total_ticks, None  # a run with no target
        self.cs_enabled = bool(use_current_sense)
        self.drive_direction = self.direction
        self.duty = speed
        self._check_current()

    def _check_current(self) -> None:
        """PCINT1_vect: the current-sense pin drops while the motor is driven into a jam."""
        if self._jammed and self.duty and self.cs_enabled:
            self._stop_motor()
            self.dispensing = False
            self.target = 0.0
            self.led = "current_sense"
            self.over_current = True

    def _dispense_ticks(self, ticks: int, speed: int) -> None:  # dispense_ticks()
        if self.dispensing or ticks == 0:
            return
        self.target = self.g_ticks + ticks
        self.dispensing = True
        self._run_from, self._run_target = self.total_ticks, ticks
        self._set_motor_speed(speed, 1)

    def _run_motor_timed(self, ms: int) -> None:  # run_motor_timed(): a busy loop
        if ms == 0:
            return
        self._set_motor_speed(255, 1)
        self._busy_until = time.monotonic() + ms / 1000 / self._scale

    # ------------------------------------------------------------------- the wire

    @_locked
    def hear(self, data: bytes) -> bytes:
        """Feed bytes from the Pi; return what this dispenser sends back."""
        self._advance()
        out = bytearray()
        if self._busy_until is None and self._uart:  # back from a timed run: what the UART kept
            stale, self._uart = bytes(self._uart), bytearray()
            for b in stale:
                self._byte(b, out)
        for b in data:
            self._byte(b, out)
        if self.mode == "packet" and self._busy_until is None:
            self._idle()
        return bytes(out)

    def _byte(self, b: int, out: bytearray) -> None:
        if self._busy_until is not None:  # run_motor_timed(): nobody reads the UART
            if len(self._uart) < 2:
                self._uart.append(b)
        elif self.mode == "id":  # address_exchange()
            if b == 0xFF:
                self.mode = "packet"
            elif b == ord("?"):
                out.append(self.id)
            elif b == ord("!"):
                self._bangs += 1
                if self._bangs == 3:
                    self.mode = "text"
        elif self.mode in ("text", "commtest"):  # receive_cmd() / comm_test(): echo
            out.append(b)
            if self.mode == "text" and b == ord("\r"):
                out.append(ord("\n"))
        elif self.mode == "packet":
            self._packet_byte(b, out)
        # "dead" and "conflict" (id_conflict()): nothing until the power is cycled / a reset

    def _packet_byte(self, b: int, out: bytearray) -> None:
        """common/serial.c receive_packet(), one byte at a time."""
        if self._await_ack:  # send_packet() waits for one byte back, whatever it is
            self._await_ack = False
        elif self._data is None:  # looking for the 0xFF 0xFF header
            if b == 0xFF:
                self._header += 1
                if self._header == 2:
                    self._data = bytearray()
            elif self._header:
                self._header = 0
                self._respond(p.ACK_INVALID_HEADER, out)
        elif b == 0xFF:
            self._header, self._data = 0, None
            self._respond(p.ACK_HEADER_IN_PACKET, out)
        else:
            self._data.append(b)
            if len(self._data) == p.RAW_PACKET_SIZE:
                packet = _unpack7(bytes(self._data))
                self._header, self._data = 0, None
                self._packet_dest = packet[0]
                crc_ok = _crc16(packet[:6]) == int.from_bytes(packet[6:8], "little")
                self._respond(p.ACK_OK if crc_ok else p.ACK_CRC_FAIL, out)
                if crc_ok and packet[0] in (self.id, p.DEST_BROADCAST):
                    self._command(packet, out)

    def _respond(self, ack: int, out: bytearray) -> None:
        """The ACK goes out twice, and only if the last packet unpacked (this one, unless the
        header was bad) was addressed to this dispenser."""
        if self._packet_dest == self.id:
            out += bytes([ack, ack])

    def _send(self, out: bytearray, ptype: int, payload: bytes) -> None:
        """send_packet(): dest 0, then wait for one byte from the Pi."""
        body = bytes([0, ptype]) + payload.ljust(4, b"\0")
        out += b"\xff\xff" + _pack7(body + _crc16(body).to_bytes(2, "little"))
        self._await_ack = True

    def _command(self, packet: bytes, out: bytearray) -> None:
        """The switch in main()."""
        ptype, data = packet[1], packet[2:6]
        u16 = lambda n: int.from_bytes(data[2 * n:2 * n + 2], "little")
        cs = self.over_current  # a stalled dispenser ignores motor and LED commands until reset
        if ptype == p.GET_VERSION:
            if self.version >= 3:  # v2 firmware ACKs and never answers
                self._send(out, ptype, bytes([self.version]))
        elif ptype == p.SET_MOTOR_SPEED:
            if not cs:
                self._set_motor_speed(data[0], data[1])
        elif ptype == p.SET_MOTOR_DIRECTION:
            if not cs and data[0] in (p.MOTOR_DIRECTION_FORWARD, p.MOTOR_DIRECTION_BACKWARD):
                self.direction = data[0]
        elif ptype == p.TICK_DISPENSE:
            if not cs:
                self._dispense_ticks(u16(0), 255)  # (uint16_t)p.p.uint32
        elif ptype == p.TICK_SPEED_DISPENSE:
            if not cs:
                self._dispense_ticks(u16(0), u16(1) & 0xFF)
        elif ptype == p.TIME_DISPENSE:
            if not cs:
                self._run_motor_timed(u16(0))  # (uint16_t)p.p.uint32
        elif ptype == p.IS_DISPENSING:
            self._send(out, ptype, bytes([int(self.dispensing), int(self.over_current)]))
        elif ptype == p.LIQUID_LEVEL:
            self._send(out, ptype, self.measured_level.to_bytes(2, "little"))
        elif ptype == p.UPDATE_LIQUID_LEVEL:
            self.measured_level = self.level
        elif ptype == p.GET_LIQUID_THRESHOLDS:
            low = self.low_threshold if self.low_threshold not in (None, 0, 0xFFFF) else DEFAULT_LIQUID_LOW_THRESHOLD
            out_ = self.out_threshold if self.out_threshold not in (None, 0, 0xFFFF) else DEFAULT_LIQUID_OUT_THRESHOLD
            self._send(out, ptype, low.to_bytes(2, "little") + out_.to_bytes(2, "little"))
        elif ptype == p.SET_LIQUID_THRESHOLDS:
            self.low_threshold, self.out_threshold = u16(0), u16(1)
        elif ptype == p.SAVED_TICK_COUNT:
            self._send(out, ptype, ((int(self.g_ticks) + self.eeprom_ticks) & 0xFFFF).to_bytes(2, "little"))
        elif ptype == p.RESET_SAVED_TICK_COUNT:
            if not self.dispensing:
                self.g_ticks, self.eeprom_ticks = 0.0, 0
        elif ptype == p.FLUSH_SAVED_TICK_COUNT:  # forced: zeroes the counter even mid-dispense
            self.eeprom_ticks += int(self.g_ticks)
            self.g_ticks = 0.0
        elif ptype == p.LED_OFF or (ptype in LED_NAMES and not cs):
            self.led = LED_NAMES[ptype]
        elif ptype == p.ID_CONFLICT:
            self.id_conflict = True
            self.mode = "conflict"
        elif ptype == p.COMM_TEST:
            self.mode = "commtest"
        # PING, SET_CS_THRESHOLD and the custom LED pattern packets: ACKed, nothing to model

    # ------------------------------------------------------------------- sim page

    @_locked
    def snapshot(self) -> dict:
        """State for the sim page."""
        self._advance()
        low = self.low_threshold if self.low_threshold not in (None, 0, 0xFFFF) else DEFAULT_LIQUID_LOW_THRESHOLD
        out = self.out_threshold if self.out_threshold not in (None, 0, 0xFFFF) else DEFAULT_LIQUID_OUT_THRESHOLD
        return {"id": self.id, "led": self.led, "running": self._rate() > 0,
                "reverse": (self.drive_direction if self.duty else self.direction) != p.MOTOR_DIRECTION_FORWARD,
                "ticks": round(self.total_ticks, 1),
                "run_ticks": round(self.total_ticks - self._run_from, 1),
                "run_target": self._run_target,
                "level": self.level, "low": low, "out": out,
                "stalled": self.over_current, "jammed": self._jammed, "id_conflict": self.id_conflict}


class SimBus:
    """Fake serial port + router. Use `.serial` and `.router` with the Driver."""

    # How much faster than real time everything on the hardware side runs: pumps, bytes on the
    # wire, read timeouts, the router's pauses. Tests set it high so pours finish at once.
    time_scale = 1.0

    def __init__(self, dispensers: dict[int, SimDispenser]):
        self.ports = dispensers  # router port -> dispenser
        for d in dispensers.values():
            d.bus = self
        # Tests: fault(data) is asked about every write and may answer "lost" (no dispenser
        # hears it) or "no reply" (they hear it, the Pi hears nothing back).
        self.fault = None
        self.selected = 0  # the router firmware's setup() selects port 0
        self.sync_on = False
        self.timeout: float | None = 2.0
        self._in: collections.deque[tuple[float, int]] = collections.deque()  # (arrives at, byte)
        self._line_free = 0.0  # when the Pi's last byte has left
        self.serial = _SimSerial(self)
        self.router = _SimRouter(self)

    @classmethod
    def with_dispensers(cls, n: int, **kw) -> SimBus:
        return cls({port: SimDispenser(dispenser_id=port + 1, **kw) for port in range(n)})


class _SimSerial:
    """Stands in for pyserial: bytes take time (9600 baud), and a read waits until it has what
    was asked for or its timeout runs out."""

    def __init__(self, bus: SimBus):
        self.bus = bus

    @property
    def timeout(self):
        return self.bus.timeout

    @timeout.setter
    def timeout(self, v):
        self.bus.timeout = v

    @property
    def time_scale(self) -> float:
        """How much faster than real time the pumps run (the driver times pours by it)."""
        return self.bus.time_scale

    def write(self, data: bytes) -> int:
        bus = self.bus
        byte = BYTE_SECONDS / bus.time_scale
        sent = max(time.monotonic(), bus._line_free) + len(data) * byte
        bus._line_free = sent
        fault = bus.fault(bytes(data)) if bus.fault else None
        if fault == "lost":
            return len(data)
        for port, d in list(bus.ports.items()):
            reply = d.hear(data)
            if port == bus.selected and fault != "no reply":  # only the selected dispenser's line is relayed
                for n, b in enumerate(reply, 1):
                    bus._in.append((sent + n * byte, b))
        return len(data)

    def read(self, n: int) -> bytes:
        bus = self.bus
        timeout = bus.timeout
        deadline = None if timeout is None else time.monotonic() + timeout / bus.time_scale
        while True:
            now = time.monotonic()
            ready = sum(1 for at, _ in bus._in if at <= now)
            if ready >= n or (deadline is not None and now >= deadline):
                return bytes(bus._in.popleft()[1] for _ in range(min(n, ready)))
            waits = [at for at, _ in bus._in if at > now][:1] + ([deadline] if deadline is not None else [])
            if not waits:
                raise RuntimeError("simulated read with no timeout and nothing on its way")
            time.sleep(max(0.0, min(waits) - now))

    def reset_input_buffer(self) -> None:
        """Drops what has arrived; bytes still on the wire arrive afterwards, as on a real port."""
        now = time.monotonic()
        while self.bus._in and self.bus._in[0][0] <= now:
            self.bus._in.popleft()

    def reset_output_buffer(self) -> None:
        pass

    def close(self) -> None:
        pass


class _SimRouter:
    """Stands in for hw/router.py's RouterSelect and the router firmware behind it."""

    fast = True  # 8 MHz

    def __init__(self, bus: SimBus):
        self.bus = bus

    def open(self) -> None:
        pass

    def close(self) -> None:
        pass

    def reset(self, watch=None) -> None:
        """firmware/router/router.c main(): setup() selects port 0 and switches sync off, then
        the reset line is pulsed. RouterSelect.reset() waits for the pulse before returning."""
        self.bus.selected = 0
        self.bus.sync_on = False
        for d in self.bus.ports.values():
            d.reset_line()
        time.sleep(RESET_PULSE_WAIT / self.bus.time_scale)

    def select(self, port: int) -> None:
        if 0 <= port < 15:
            self.bus.selected = port
            time.sleep(SELECT_SECONDS / self.bus.time_scale)

    def sync(self, on: bool) -> None:
        self.bus.sync_on = on
