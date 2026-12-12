"""I2C link to the router board, which connects the Pi's serial port to one dispenser
at a time (or all of them for broadcasts). Ported from ui/bartendro/router/dispenser_select.py.
"""

from __future__ import annotations

import logging
import time

from .state import HwState

log = logging.getLogger(__name__)

ROUTER_BUS = 1
ROUTER_ADDRESS = 4
CMD_SYNC_ON = 251
CMD_SYNC_OFF = 252
CMD_PING = 253
CMD_COUNT = 254
CMD_RESET = 255

# Router timing after a reset command. The 15-port router runs at 1 MHz, not the 8 MHz its
# firmware assumes (CKDIV8 fuse left set: firmware/router/Makefile sets no fuses), so every
# firmware delay is 8x longer. Measured 2026-12-12: reset pulse 0.90 s after the command, then
# ~16 s before it acts on another reset. (The mini-router is untested; these waits also cover
# a router that does run at 8 MHz.)
RESET_PULSE_WAIT = 1.2  # s until the dispensers have restarted: ~0.11 s at 8 MHz, ~0.9 s at 1 MHz
ROUTER_BUSY_TIME = 17.5  # s after a reset before the router acts on the next: 2.1 s / ~16.8 s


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

    def reset(self) -> None:
        """Reset the router and the dispensers; return once the dispensers have restarted.

        The router firmware (both boards) handles a reset in its main loop: re-init (which selects
        port 0), ~100 ms of blinks on the sync line, a 10 ms reset pulse to the dispensers, then a
        blocking 2 s "wait for dispensers to start up" - all 8x longer on a 1 MHz router. A reset
        sent during that wait is acted on only afterwards, in the middle of whatever comes next:
        it re-selects port 0 and restarts the dispensers. So a reset never goes out within
        ROUTER_BUSY_TIME of the last one, from any process (shared state file). Port selection
        works during the wait (it is interrupt-driven), so we only wait for the pulse.
        """
        if self.state is not None:
            last = self.state.load().get("reset_at")
            if isinstance(last, (int, float)):
                wait = last + ROUTER_BUSY_TIME - time.time()
                if 0 < wait <= ROUTER_BUSY_TIME:
                    log.info("router still busy with the last reset: waiting %.1f s", wait)
                    time.sleep(wait)
        self._write(CMD_RESET)
        if self.state is not None:
            self.state.update(reset_at=time.time())
        time.sleep(RESET_PULSE_WAIT)

    def select(self, port: int) -> None:
        if 0 <= port < self.max_ports:
            self._write(port)
            time.sleep(0.01)

    def sync(self, on: bool) -> None:
        """LED sync line, used to start LED animations on all dispensers at once."""
        self._write(CMD_SYNC_ON if on else CMD_SYNC_OFF)
