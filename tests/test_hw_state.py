"""Router reset timing and reusing dispensers across processes (slow 15-port router, 2026-12-12)."""

import pytest

from bartendro.hw import router as router_mod
from bartendro.hw.driver import Driver
from bartendro.hw.router import CMD_RESET, RESET_PULSE_WAIT, ROUTER_BUSY_TIME, RouterSelect
from bartendro.hw.simulator import SimBus, SimDispenser
from bartendro.hw.state import HwState


@pytest.fixture(autouse=True)
def fast_pumps(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 1000.0)


def test_state_round_trip_and_bad_files(tmp_path):
    st = HwState(tmp_path / "hw.json")
    assert st.load() == {}
    st.update(reset_at=12.5)
    st.update(dispensers=[[0, 16]])
    assert st.load() == {"reset_at": 12.5, "dispensers": [[0, 16]]}
    (tmp_path / "hw.json").write_text("not json")
    assert st.load() == {}


class FakeBus:
    def __init__(self):
        self.written = []

    def write_byte(self, address, byte):
        self.written.append(byte)


def router_with_clock(monkeypatch, tmp_path, now):
    clock = {"now": now, "sleeps": []}
    monkeypatch.setattr(router_mod.time, "time", lambda: clock["now"])

    def sleep(s):
        clock["sleeps"].append(round(s, 3))
        clock["now"] += s
    monkeypatch.setattr(router_mod.time, "sleep", sleep)
    r = RouterSelect(state=HwState(tmp_path / "hw.json"))
    r._bus = FakeBus()
    return r, clock


def test_reset_waits_out_the_last_reset(monkeypatch, tmp_path):
    r, clock = router_with_clock(monkeypatch, tmp_path, now=1000.0)
    r.reset()
    assert r._bus.written == [CMD_RESET]
    assert clock["sleeps"] == [RESET_PULSE_WAIT]  # nothing to wait for the first time
    clock["now"] += 3.0
    clock["sleeps"].clear()
    r.reset()  # 3 s + the pulse wait after the first: the router is still busy
    assert clock["sleeps"] == [round(ROUTER_BUSY_TIME - 3.0 - RESET_PULSE_WAIT, 3), RESET_PULSE_WAIT]
    assert HwState(tmp_path / "hw.json").load()["reset_at"] == pytest.approx(clock["now"] - RESET_PULSE_WAIT)


def test_reset_long_after_the_last_one_does_not_wait(monkeypatch, tmp_path):
    HwState(tmp_path / "hw.json").update(reset_at=0.0)
    r, clock = router_with_clock(monkeypatch, tmp_path, now=1000.0)
    r.reset()
    assert clock["sleeps"] == [RESET_PULSE_WAIT]


def counting_resets(bus):
    count = {"n": 0}
    real_reset = bus.router.reset

    def reset():
        count["n"] += 1
        real_reset()
    bus.router.reset = reset
    return count


def test_connect_reuses_the_last_discovery_without_a_reset(tmp_path):
    bus = SimBus({0: SimDispenser(0x10), 1: SimDispenser(0x35)})
    resets = counting_resets(bus)
    st = HwState(tmp_path / "hw.json")
    first = Driver(bus.serial, bus.router, state=st)
    first.connect()  # nothing saved yet: full discovery
    assert resets["n"] == 1
    assert st.load()["dispensers"] == [[0, 0x10, 3], [1, 0x35, 3]]

    second = Driver(bus.serial, bus.router, state=st)  # e.g. the next bartendro-hw command
    second.connect()
    assert resets["n"] == 1  # reused, no reset
    assert [(d.port, d.id) for d in second.dispensers] == [(0, 0x10), (1, 0x35)]
    assert second.version == first.version == 3
    assert "reusing 2 dispenser(s)" in second.startup_log[0]
    assert all(second.ping(i) for i in range(2))


def test_connect_discovers_when_a_saved_dispenser_is_gone(tmp_path):
    bus = SimBus({0: SimDispenser(0x10), 1: SimDispenser(0x35)})
    resets = counting_resets(bus)
    st = HwState(tmp_path / "hw.json")
    Driver(bus.serial, bus.router, state=st).connect()
    del bus.ports[1]  # unplugged
    d = Driver(bus.serial, bus.router, state=st)
    d.connect()
    assert resets["n"] == 2
    assert [(x.port, x.id) for x in d.dispensers] == [(0, 0x10)]


def test_discover_ignores_the_saved_list_and_bad_entries_are_not_reused(tmp_path):
    bus = SimBus({0: SimDispenser(0x10)})
    resets = counting_resets(bus)
    st = HwState(tmp_path / "hw.json")
    st.update(dispensers=[[20, 5]], version=3)  # port out of range
    d = Driver(bus.serial, bus.router, state=st)
    d.connect()
    assert resets["n"] == 1 and d.count() == 1
    d.connect(resume=False)  # bartendro-hw discover / the Reset button: always resets
    assert resets["n"] == 2


def test_resume_accepts_the_old_two_field_entries(tmp_path):
    bus = SimBus({0: SimDispenser(0x10), 1: SimDispenser(0x35)})
    Driver(bus.serial, bus.router).discover()  # dispensers now in packet mode
    st = HwState(tmp_path / "hw.json")
    st.update(dispensers=[[0, 0x10], [1, 0x35]], version=3)  # saved before per-dispenser versions
    d = Driver(bus.serial, bus.router, state=st)
    d.connect()
    assert [x.version for x in d.dispensers] == [3, 3] and "reusing" in d.startup_log[0]
