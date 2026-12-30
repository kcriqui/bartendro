"""I2C link to the router board, which connects the Pi's serial port to one dispenser
at a time (or all of them for broadcasts). Ported from ui/bartendro/router/dispenser_select.py.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from .state import HwState

log = logging.getLogger(__name__)

ROUTER_BUS = 1
ROUTER_ADDRESS = 4
CMD_SYNC_ON = 251
CMD_SYNC_OFF = 252
CMD_PING = 253
CMD_COUNT = 254
CMD_RESET = 255

# Router timing after a reset command. Some 15-port routers run at 1 MHz, not the 8 MHz their
# firmware assumes (CKDIV8 fuse left set: firmware/router/Makefile sets no fuses), so every
# firmware delay is 8x longer. Measured 2026-12-12: reset pulse 0.90 s after the command, then
# ~16 s before it acts on another reset. On an 8 MHz one (measured 2026-12-30): 0.12 s, and a
# reset 3.5 s after the last was acted on at once. So the time to the pulse tells them apart, and
# each reset is timed (`watch`); a router that couldn't be timed (the mini-router is untested)
# gets the long wait.
RESET_PULSE_WAIT = 1.2  # s until the dispensers have restarted: ~0.11 s at 8 MHz, ~0.9 s at 1 MHz
ROUTER_BUSY_TIME = 17.5  # s after a reset before the router acts on the next: ~16.8 s at 1 MHz
ROUTER_BUSY_FAST = 3.5  # ...on a router seen to run at 8 MHz: 2.1 s
FAST_PULSE = (0.08, 0.4)  # s from the command to the pulse on an 8 MHz router (at 1 MHz: 0.9)


class RouterError(Exception):
    pass


class RouterSelect:
    """Selects the dispenser port (0-14) the serial line is routed to."""

    def __init__(self, bus: int = ROUTER_BUS, address: int = ROUTER_ADDRESS, max_ports: int = 15,
                 state: HwState | None = None):
        self.bus_number = bus
        self.state = state  # shared with other processes: when the router was last reset
        self.address = address
        self.max_ports = max_ports
        self._bus = None

    def open(self) -> None:
        try:
            from smbus2 import SMBus
        except ImportError as e:
            raise RouterError("smbus2 is not installed (pip install smbus2)") from e
        try:
            self._bus = SMBus(self.bus_number)
        except OSError as e:
            raise RouterError(
                f"cannot open I2C bus {self.bus_number}: {e}. Is I2C enabled (raspi-config)?"
            ) from e

    def close(self) -> None:
        if self._bus is not None:
            self._bus.close()
            self._bus = None

    def _write(self, byte: int) -> None:
        try:
            self._bus.write_byte(self.address, byte)
        except OSError as e:
            log.warning("router write failed (%s), retrying once", e)
            try:
                self._bus.write_byte(self.address, byte)
            except OSError as e2:
                raise RouterError(f"cannot write to router at I2C address {self.address}: {e2}") from e2

    def reset(self, watch: Callable[[float], float | None] | None = None) -> None:
        """Reset the router and the dispensers; return once the dispensers have restarted.

        The router firmware (both boards) handles a reset in its main loop: re-init (which selects
        port 0), ~100 ms of blinks on the sync line, a 10 ms reset pulse to the dispensers, then a
        blocking 2 s "wait for dispensers to start up" - all 8x longer on a 1 MHz router. A reset
        sent during that wait is acted on only afterwards, in the middle of whatever comes next:
        it re-selects port 0 and restarts the dispensers. So a reset never goes out within
        ROUTER_BUSY_TIME of the last one, from any process (shared state file). Port selection
        works during the wait (it is interrupt-driven), so we only wait for the pulse.

        `watch(seconds)`: called right after the command; returns how long the dispensers took to
        restart, or None if they hadn't after `seconds`. If that shows an 8 MHz router, the next
        reset only has to wait ROUTER_BUSY_FAST. Judged anew at every reset.
        """
        if self.state is not None:
            saved = self.state.load()
            last, busy = saved.get("reset_at"), saved.get("router_busy")
            busy = ROUTER_BUSY_FAST if busy == ROUTER_BUSY_FAST else ROUTER_BUSY_TIME
            if isinstance(last, (int, float)):
                wait = last + busy - time.time()
                if 0 < wait <= busy:
                    log.info("router still busy with the last reset: waiting %.1f s", wait)
                    time.sleep(wait)
        self._write(CMD_RESET)
        if self.state is not None:
            self.state.update(reset_at=time.time(), router_busy=ROUTER_BUSY_TIME)
        took = None
        if watch is not None:
            try:
                took = watch(FAST_PULSE[1])
            except RouterError as e:
                log.warning("could not time the router's reset: %s", e)
        if took is not None and FAST_PULSE[0] <= took <= FAST_PULSE[1]:
            log.info("router runs at 8 MHz (reset pulse after %.2f s)", took)
            if self.state is not None:
                self.state.update(router_busy=ROUTER_BUSY_FAST)
        time.sleep(RESET_PULSE_WAIT)  # also after `watch`: the others may take a moment longer

    def select(self, port: int) -> None:
        if 0 <= port < self.max_ports:
            self._write(port)
            time.sleep(0.01)

    @property
    def fast(self) -> bool:
        """Was it seen to run at 8 MHz at the last reset? False: slow (1 MHz), or not known."""
        return self.state is not None and self.state.load().get("router_busy") == ROUTER_BUSY_FAST

    def sync(self, on: bool) -> None:
        """LED sync line, used to start LED animations on all dispensers at once."""
        self._write(CMD_SYNC_ON if on else CMD_SYNC_OFF)
