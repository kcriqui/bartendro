"""Pump faults the December 2026 code review found by reading the dispenser firmware, shown on
the simulator now that it follows the firmware (tests/test_simulator.py). Each test says what
the bot should do. One not fixed yet is marked as an expected failure (strict: the fix has to
remove the mark)."""

import pytest

from bartendro.hw import protocol as p
from bartendro.hw.driver import TICKS_PER_ML, Driver, OverCurrentError
from bartendro.hw.simulator import SimBus


def make(n: int) -> tuple[SimBus, Driver]:
    bus = SimBus.with_dispensers(n)
    d = Driver(bus.serial, bus.router)
    d.discover()
    return bus, d


def fail_once(bus: SimBus, ptype: int, dispenser_id: int, how: str) -> None:
    """The first packet of this type to this dispenser is "lost", or gets "no reply"."""
    left = [1]

    def fault(data: bytes):
        if left[0] and len(data) == 12 and tuple(p.unpack_7bit(data[2:])[:2]) == (dispenser_id, ptype):
            left[0] = 0
            return how
        return None
    bus.fault = fault


def test_the_drink_after_a_stalled_pour_is_right(monkeypatch):
    # Was: #2 and #3 were stopped a few ticks into 60 ml, stayed "dispensing" through the Reset,
    # and ran the rest of the old count into the next drink (48 and 50 ml for 20).
    monkeypatch.setattr(SimBus, "time_scale", 10.0)
    bus, d = make(3)
    bus.ports[0].jammed = True
    with pytest.raises(OverCurrentError):
        d.pour_ml({0: 30, 1: 60, 2: 60}, mixing="matched", max_speed=192)
    bus.ports[0].jammed = False
    d.discover()  # the Reset button
    before = {i: bus.ports[i].poured_ticks for i in (1, 2)}
    d.pour_ml({1: 20, 2: 20}, mixing="matched", max_speed=192, timeout=15)
    assert [bus.ports[i].poured_ticks - before[i] for i in (1, 2)] == [int(20 * TICKS_PER_ML)] * 2


def test_a_lost_ack_does_not_pour_a_short_burst_twice(monkeypatch):
    # Was: the driver waited 2 s for the ACK, then found the 1 s burst over and sent it again.
    monkeypatch.setattr(SimBus, "time_scale", 10.0)
    bus, d = make(1)
    fail_once(bus, p.TICK_SPEED_DISPENSE, 1, "no reply")
    d.pour_ml({0: 10}, always_fast=True)
    assert bus.ports[0].poured_ticks == int(10 * TICKS_PER_ML)
    assert d.stats["retried"] == 0


def test_a_lost_start_command_is_sent_again(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 10.0)
    bus, d = make(1)
    fail_once(bus, p.TICK_SPEED_DISPENSE, 1, "lost")
    d.pour_ml({0: 10}, always_fast=True)
    assert bus.ports[0].poured_ticks == int(10 * TICKS_PER_ML)
    assert d.stats["retried"] == 1


def test_a_lost_ack_for_a_tiny_burst_is_not_sent_again(monkeypatch, caplog):
    # 3 ticks are over before anyone can ask: sending again could pour it twice
    monkeypatch.setattr(SimBus, "time_scale", 10.0)
    bus, d = make(1)
    fail_once(bus, p.TICK_SPEED_DISPENSE, 1, "no reply")
    assert d.dispense_ticks(0, 3)
    assert d.stats["start unsure"] == 1 and "too late to tell" in caplog.text
    while bus.ports[0].turning:
        pass
    assert bus.ports[0].poured_ticks == 3


def test_a_lost_slow_down_does_not_restart_the_pump(monkeypatch):
    # Was: retried 2 s later, after the burst, it ran the pump with no count until the pour ended.
    monkeypatch.setattr(SimBus, "time_scale", 10.0)
    bus, d = make(2)
    fail_once(bus, p.SET_MOTOR_SPEED, 2, "lost")
    d.pour_ml({0: 60, 1: 15})  # 15 ml goes at half speed: a kick start, then the slow-down
    assert bus.ports[1].poured_ticks == int(15 * TICKS_PER_ML)


@pytest.mark.xfail(strict=True, reason="with many pumps the slow-downs come too late and every pump runs at full speed")
def test_ten_pumps_are_all_slowed_to_the_speed_cap(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 1.0)  # real time: this one is about time on the wire
    bus, d = make(10)
    slowed = []
    real = d.set_motor_speed
    d.set_motor_speed = lambda i, speed: slowed.append(i) or real(i, speed)
    d.pour_ml({i: 15 for i in range(10)}, mixing="matched", max_speed=192)
    assert [bus.ports[i].poured_ticks for i in range(10)] == [int(15 * TICKS_PER_ML)] * 10  # amounts are right
    assert sorted(slowed) == list(range(10))
