import logging
import time

import pytest

from bartendro.cli import main
from bartendro.hw import driver as driver_mod
from bartendro.hw import protocol as p
from bartendro.hw.driver import (
    MIN_SPEED,
    TICKS_PER_ML,
    Driver,
    DriverError,
    OverCurrentError,
    pour_schedule,
    pump_rate,
    speed_fraction,
)
from bartendro.hw.simulator import SimBus, SimDispenser


@pytest.fixture(autouse=True)
def fast_pumps(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 1000.0)


def make(bus):
    d = Driver(bus.serial, bus.router)
    d.discover()
    return d


def test_discovers_full_bot():
    bus = SimBus.with_dispensers(15)
    d = make(bus)
    assert d.count() == 15
    assert [x.port for x in d.dispensers] == list(range(15))
    assert d.version == 3
    assert all(x.led == "idle" for x in bus.ports.values())
    assert all(d.ping(i) for i in range(15))


def test_discovers_small_bot_with_gaps():
    # 3-pump bot plugged into ports 0, 1 and 5
    bus = SimBus({0: SimDispenser(10), 1: SimDispenser(11), 5: SimDispenser(12)})
    d = make(bus)
    assert [(x.index, x.port, x.id) for x in d.dispensers] == [(0, 0, 10), (1, 1, 11), (2, 5, 12)]


def test_id_queries_are_sent_one_at_a_time(monkeypatch):
    # A "???" burst gets garbled by the 15-port router's relay (real bot, 2026-12-12): the reply
    # to one '?' overlaps the next. Discovery must send each '?' on its own.
    bus = SimBus.with_dispensers(2)
    writes = []
    real_write = bus.serial.write
    monkeypatch.setattr(bus.serial, "write", lambda data: writes.append(bytes(data)) or real_write(data))
    d = make(bus)
    assert d.count() == 2
    assert b"?" in writes
    assert not any(w.count(b"?") > 1 for w in writes)


def test_ports_limits_discovery():
    # mini-router: only ports 0-2 exist, so a dispenser on port 5 is never seen
    bus = SimBus({0: SimDispenser(10), 2: SimDispenser(12), 5: SimDispenser(15)})
    d = Driver(bus.serial, bus.router, ports=3)
    d.discover()
    assert [(x.port, x.id) for x in d.dispensers] == [(0, 10), (2, 12)]


class StuckLow:
    """A port whose line reads 0 for every id query (a real dispenser with id 0 says nothing)."""
    bus = None

    def hear(self, data):
        return bytes(data.count(b"?"))

    def reset_line(self):
        pass


def test_id_zero_is_ignored_and_duplicates_are_dropped():
    bus = SimBus({0: StuckLow(), 1: SimDispenser(7), 2: SimDispenser(7), 3: SimDispenser(9)})
    d = make(bus)
    assert [x.id for x in d.dispensers] == [9]
    assert d.id_conflicts == [(7, [1, 2])]
    assert bus.ports[1].id_conflict or bus.ports[2].id_conflict


class EmptyJack:
    """A port with nothing plugged in, whose open input picks up what we send (real bot, 2026-12-30:
    it answered the id query's '?', 3F, with 3F). `every`: it only picks up every n-th write."""
    bus = None

    def __init__(self, every=1):
        self.every, self.writes = every, 0

    def hear(self, data):
        self.writes += 1
        return data if self.writes % self.every == 0 else b""

    def reset_line(self):
        pass


@pytest.mark.parametrize("empty", [0, 4, 14])
def test_an_empty_jack_that_echoes_is_not_a_dispenser(empty):
    bus = SimBus.with_dispensers(15)
    bus.ports[empty] = EmptyJack()
    d = make(bus)
    assert [x.port for x in d.dispensers] == [i for i in range(15) if i != empty]
    assert [x.index for x in d.dispensers] == list(range(14))
    assert any(f"port {empty}: id 3F doesn't answer" in line for line in d.startup_log)
    assert all(d.ping(i) for i in range(14))
    assert all(x.led == "idle" for port, x in bus.ports.items() if port != empty)


def test_empty_jacks_dont_look_like_dispensers_with_the_same_id():
    # nor take a real dispenser that does have id 3F down with them
    bus = SimBus({0: EmptyJack(), 1: SimDispenser(0x3F), 2: EmptyJack(), 3: SimDispenser(9, version=2)})
    d = make(bus)
    assert [(x.index, x.port, x.id, x.version) for x in d.dispensers] == [(0, 1, 0x3F, 3), (1, 3, 9, 2)]
    assert d.id_conflicts == []
    assert not bus.ports[1].id_conflict


def test_numbering_by_port_leaves_a_gap():
    bus = SimBus.with_dispensers(5)
    del bus.ports[2]
    d = Driver(bus.serial, bus.router, ports=5)
    d.discover()
    assert (d.indexes(), d.missing()) == ([0, 1, 2, 3], [])
    d.number_by_port(True)
    assert (d.indexes(), d.missing()) == ([0, 1, 3, 4], [2])
    known = [[x.port, x.id, x.version] for x in d.dispensers]
    assert d.resume(known) and d.indexes() == [0, 1, 3, 4]  # also when reused, or found again
    d.discover()
    assert d.indexes() == [0, 1, 3, 4] and d.stuck() == []
    d.pour_ml({4: 30})
    assert [port for port, x in bus.ports.items() if x.poured_ticks] == [4]
    with pytest.raises(DriverError, match="no dispenser #3"):
        d.ping(2)


def test_only_empty_jacks_means_no_dispensers():
    bus = SimBus({0: EmptyJack(), 1: EmptyJack(every=2)})
    assert make(bus).dispensers == []


def test_a_dispenser_that_loses_a_packet_or_two_is_kept():
    # v2 gives no version, so only the ping shows it is there: two lost pings mustn't drop it
    bus = SimBus.with_dispensers(2, version=2)
    lost = []

    def fault(data):
        body = p.decode(data[2:])[1] if len(data) > 2 and data[:2] == b"\xff\xff" else b""
        if body and body[1] == p.PING and len(lost) < 2:
            lost.append(data)
            return "lost"

    bus.fault = fault
    assert make(bus).count() == 2
    assert len(lost) == 2


def test_v2_firmware_has_no_version_reply():
    bus = SimBus.with_dispensers(2, version=2)
    assert make(bus).version == 2


def test_mixed_firmware_versions_are_detected_per_dispenser():
    bus = SimBus({0: SimDispenser(1), 1: SimDispenser(2, version=2), 2: SimDispenser(3)})
    d = make(bus)
    assert [x.version for x in d.dispensers] == [3, 2, 3]
    assert [x.reverses for x in d.dispensers] == [True, False, True]
    assert d.version == 3  # follows #1, as in the old app
    d.pour_ml({0: 20, 1: 20, 2: 20}, mixing="matched")  # v2 pours like the others
    assert all(bus.ports[i].poured_ticks == int(20 * TICKS_PER_ML) for i in range(3))


def test_pour_sends_ticks_and_waits():
    bus = SimBus.with_dispensers(3)
    d = make(bus)
    d.pour_ml({0: 30, 2: 10})
    assert bus.ports[0].poured_ticks == int(30 * TICKS_PER_ML)
    assert bus.ports[2].poured_ticks == int(10 * TICKS_PER_ML)
    assert bus.ports[1].poured_ticks == 0
    assert not any(x.dispensing for x in bus.ports.values())


def test_over_current_raises():
    bus = SimBus.with_dispensers(1)
    d = make(bus)
    bus.ports[0].over_current = True
    with pytest.raises(OverCurrentError):
        d.pour_ml({0: 30})


def test_after_a_stall_the_other_pumps_finish_their_counts(monkeypatch):
    # They can't be cut short: a dispenser stopped part-way stays "dispensing" (Driver._let_finish)
    monkeypatch.setattr(SimBus, "time_scale", 20.0)
    bus = SimBus.with_dispensers(3)
    d = make(bus)
    bus.ports[0].jammed = True
    with pytest.raises(OverCurrentError, match="pump #1 stalled"):
        d.pour_ml({0: 30, 1: 100, 2: 100})
    assert [bus.ports[i].poured_ticks for i in range(3)] == [0, 278, 278]
    assert not any(x.turning or x.dispensing for x in bus.ports.values())
    bus.ports[0].jammed = False
    d.discover()
    assert d.stuck() == []


def test_a_pulsed_pour_cut_short_starts_no_more_bursts(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 20.0)
    bus = SimBus.with_dispensers(3)
    d = make(bus)
    starts = []
    real = d.dispense_ticks
    d.dispense_ticks = lambda i, ticks, speed=255: starts.append(i) or real(i, ticks, speed)
    bus.ports[0].jammed = True
    with pytest.raises(OverCurrentError):
        d.pour_ml({0: 120, 1: 60, 2: 60}, mixing="pulsed")
    assert starts == [0, 1, 2]  # one burst each, then the stall was seen
    assert 0 < bus.ports[1].poured_ticks < 166 and not any(x.dispensing for x in bus.ports.values())


def test_a_pour_out_of_time_stops_the_pumps_and_they_are_stuck(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 10.0)
    bus = SimBus.with_dispensers(3)
    d = make(bus)
    with pytest.raises(DriverError, match="did not finish"):
        d.pour_ml({0: 500, 1: 500}, timeout=0.3)
    assert not any(x.turning for x in bus.ports.values())
    assert d.stuck() == [0, 1]  # stopped part-way: they still count themselves as dispensing
    d.discover()
    assert d.stuck() == [0, 1]  # the router's reset doesn't clear it
    for x in bus.ports.values():
        x.power_cycle()
    d.discover()
    assert d.stuck() == []


def test_after_a_failed_start_the_pumps_already_running_finish(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 20.0)
    bus = SimBus.with_dispensers(2)
    d = make(bus)
    real = d.dispense_ticks
    monkeypatch.setattr(d, "dispense_ticks", lambda i, *a: False if i == 1 else real(i, *a))
    with pytest.raises(DriverError, match="dispenser #2 failed"):
        d.pour_ml({0: 100, 1: 100})
    assert bus.ports[0].poured_ticks == 278 and not bus.ports[0].turning and d.stuck() == []


def test_measuring_speeds_after_a_stall_the_others_finish_their_step(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 20.0)
    bus = SimBus.with_dispensers(3)
    d = make(bus)
    bus.ports[1].jammed = True
    with pytest.raises(OverCurrentError, match="pump #2 stalled"):
        d.measure_speeds([0, 1, 2], speeds=(255, 128), seconds=2.0)
    assert not any(x.turning for x in bus.ports.values()) and d.stuck() == []


def test_measuring_speeds_runs_off_the_count_of_a_pump_too_slow_to_finish(monkeypatch, caplog):
    monkeypatch.setattr(SimBus, "time_scale", 10.0)
    bus = SimBus.with_dispensers(2)
    d = make(bus)
    stiff = bus.ports[1]
    real_rate = stiff._rate
    stiff._rate = lambda: 0.0 if stiff.duty < 255 else real_rate()  # this pump doesn't turn below full speed
    found = d.measure_speeds([0, 1], speeds=(255, 128), seconds=2.0, stagger=0.002)
    assert 128 in found[0] and 128 not in found[1] and "didn't finish" in caplog.text
    assert not any(x.turning for x in bus.ports.values()) and d.stuck() == []


def test_liquid_levels_and_thresholds():
    bus = SimBus({0: SimDispenser(1, level=200), 1: SimDispenser(2, level=80)})
    d = make(bus)
    assert d.update_liquid_levels()
    assert [d.get_liquid_level(i) for i in range(2)] == [200, 80]
    assert d.set_liquid_level_thresholds(1, 130, 70)
    assert d.get_liquid_level_thresholds(1) == (130, 70)


def test_led_broadcast_reaches_all():
    bus = SimBus.with_dispensers(4)
    d = make(bus)
    d.led_dispense()
    assert {x.led for x in bus.ports.values()} == {"dispense"}
    assert bus.sync_on
    d.led_off()
    assert {x.led for x in bus.ports.values()} == {"off"}
    assert bus.sync_on  # without the clock they would stay lit in their last colour


@pytest.mark.parametrize("hz, known_fast, off_by", [
    (8e6, True, 0.1), (8e6, True, -0.1), (8e6, False, 0.02), (8e6, False, -0.02),
    (1e6, False, 0.1), (1e6, False, -0.1)])
def test_the_leds_stop_at_blue_at_either_router_speed(monkeypatch, hz, known_fast, off_by):
    # The chips' clocks are only roughly right, and a fast router may not be known to be one.
    bus = SimBus.with_dispensers(2)
    d = make(bus)
    on, now = [], [0.0]
    monkeypatch.setattr(driver_mod.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    monkeypatch.setattr(d.router, "fast", known_fast, raising=False)
    monkeypatch.setattr(d.router, "sync", lambda x: on.append((x, now[0])))
    d.led_not_running()
    assert [x for x, _t in on] == [False, True, False]
    steps = (on[2][1] - on[1][1]) / (10 * 9 * 1024 / (hz * (1 + off_by)))
    red = abs(steps % 100 - 50) / 50  # firmware/dispenser/led.c: 50 steps red to blue, 50 back
    assert red < 0.25


def test_cli_simulated(capsys):
    assert main(["--sim", "3", "discover"]) == 0
    assert "Found 3 dispenser(s)" in capsys.readouterr().out
    assert main(["--sim", "3", "--yes", "pour", "2", "5"]) == 0
    assert main(["--sim", "3", "level"]) == 0
    assert main(["--sim", "3", "info", "1"]) == 0
    assert main(["--sim", "3", "--ports", "3", "discover"]) == 0


# ------------------------------------------------------------------ mixing (pour_schedule)

def test_schedule_off_starts_everything_at_once():
    plan = pour_schedule({0: (250, 255), 1: (83, 255)}, "off")
    assert plan == [(0.0, 0, 250, 255), (0.0, 1, 83, 255)]


def test_schedule_together_ends_together():
    plan = pour_schedule({0: (200, 255), 1: (80, 255)}, "together", ticks_per_second=40)
    assert plan == [(0.0, 0, 200, 255), (3.0, 1, 80, 255)]  # 5 s and 2 s: the short one starts at 3 s


def test_schedule_pulsed_spreads_the_shorter_pours():
    plan = pour_schedule({0: (240, 255), 1: (83, 255), 2: (230, 255), 3: (10, 255)}, "pulsed",
                         pulses=6, ticks_per_second=40)
    by_pump = {i: [(at, t) for at, j, t, _ in plan if j == i] for i in range(4)}
    assert by_pump[0] == [(0.0, 240)]  # the longest runs in one go
    assert by_pump[2] == [(0.0, 230)]  # nearly as long: pulsing would gain nothing
    assert [at for at, _ in by_pump[1]] == [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]  # one per sixth of 6 s
    assert [t for _, t in by_pump[1]] == [13, 13, 13, 13, 13, 18]  # the last burst takes the rest
    assert by_pump[3] == [(0.0, 10)]  # too small to split (bursts of at least MIN_PULSE_TICKS)
    assert plan == sorted(plan)


def test_schedule_half_speed_takes_longer():
    # a slow pour (half speed) can be the longest even with fewer ticks
    plan = pour_schedule({0: (100, 255), 1: (90, 85)}, "together", ticks_per_second=40)
    assert plan[0][1] == 1 and plan[1][1] == 0 and plan[1][0] > 0


def test_schedule_rejects_unknown_mode():
    with pytest.raises(DriverError, match="mixing"):
        pour_schedule({0: (10, 255)}, "stirred")


def test_speed_curve():
    assert speed_fraction(255) == 1.0 and speed_fraction(128) == 0.38
    assert 0.38 < speed_fraction(150) < 0.55  # in between: linear
    assert speed_fraction(64) == pytest.approx(0.19)  # below the curve: in proportion


def test_schedule_matched_slows_the_shorter_pours():
    # 200 ticks at the cap (192: 0.66 x 40 = 26.4 ticks/s) take ~7.6 s
    plan = pour_schedule({0: (200, 192), 1: (120, 192), 2: (40, 192)}, "matched", ticks_per_second=40)
    by_pump = {i: (at, t, speed) for at, i, t, speed in plan}
    assert by_pump[0] == (0.0, 200, 192)  # the longest runs at the cap
    at, ticks, speed = by_pump[1]
    assert ticks == 120 and MIN_SPEED < speed < 192 and at < 0.1  # slower, starts (nearly) at once
    end = lambda i: by_pump[i][0] + by_pump[i][1] / (40 * speed_fraction(by_pump[i][2]))
    assert end(1) == pytest.approx(end(0))
    at, ticks, speed = by_pump[2]
    assert speed == MIN_SPEED and at > 2  # too small to slow down enough: starts late instead
    assert end(2) == pytest.approx(end(0))


def test_matched_pour_kicks_slow_pumps_then_slows_them(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 20.0)
    bus = SimBus.with_dispensers(2)
    d = make(bus)
    starts, changes, stops = [], [], []
    real_start, real_change, real_stop = d.dispense_ticks, d.set_motor_speed, d.stop
    d.dispense_ticks = lambda i, ticks, speed=255: starts.append((i, ticks, speed)) or real_start(i, ticks, speed)
    d.set_motor_speed = lambda i, speed: changes.append((i, speed)) or real_change(i, speed)
    d.stop = lambda i: stops.append(i) or real_stop(i)
    d.pour_ml({0: 90, 1: 45}, mixing="matched", max_speed=224)
    assert [(i, s) for i, _, s in starts] == [(0, 255), (1, 255)]  # every slowed pump gets a kick start
    assert changes[0] == (0, 224) and changes[1][0] == 1 and MIN_SPEED <= changes[1][1] < 192
    assert sorted(stops) == [0, 1]  # a slowed pump is told to stop when its burst is over
    for i, ml in ((0, 90), (1, 45)):
        assert bus.ports[i].poured_ticks == int(ml * TICKS_PER_ML)
    assert not any(x.dispensing for x in bus.ports.values())


def test_max_speed_caps_every_mode(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 5.0)  # much faster and every slow-down would come too late
    bus = SimBus.with_dispensers(2)
    d = make(bus)
    sent = []
    real = d.set_motor_speed
    d.set_motor_speed = lambda i, speed: sent.append(speed) or real(i, speed)
    d.pour_ml({0: 60, 1: 30}, mixing="off", max_speed=200)
    d.pour_ml({0: 60}, mixing="matched", max_speed=50)  # below the minimum: raised to MIN_SPEED
    assert sent == [200, 200, MIN_SPEED]  # each after a kick start


def test_short_slow_bursts_run_at_full_speed():
    bus = SimBus.with_dispensers(1)
    d = make(bus)
    sent = []
    real = d.dispense_ticks
    d.dispense_ticks = lambda i, ticks, speed=255: sent.append((ticks, speed)) or real(i, ticks, speed)
    d.set_motor_speed = lambda i, speed: pytest.fail("a short burst must not be slowed after it started")
    d.pour_ml({0: 5}, mixing="matched", max_speed=192)  # 13 ticks: too short to kick, may not start slow
    assert sent == [(13, driver_mod.FULL_SPEED)]


def test_pump_rate_uses_a_measured_curve():
    curve = {"255": 30.0, "192": 30.0, "128": 10.0}  # lumpy, like pump #1: as fast at 192 as at 255
    assert pump_rate(curve, 255, 23) == 30.0 and pump_rate(curve, 160, 23) == 20.0
    assert pump_rate(curve, 64, 23) == 5.0  # below the curve: in proportion
    assert pump_rate(None, 255, 23) == 23.0 and pump_rate({"255": 30.0}, 128, 23) == pytest.approx(23 * 0.38)


def test_matched_schedule_uses_each_pumps_curve():
    # the same 100 ticks on a fast and a slow pump, with a 200-tick pour on a third
    rates = {1: {"255": 40.0, "128": 20.0}, 2: {"255": 20.0, "128": 8.0}}
    plan = pour_schedule({0: (200, 255), 1: (100, 255), 2: (100, 255)}, "matched", ticks_per_second=20,
                         rates=rates)
    by_pump = {i: (at, speed) for at, i, _, speed in plan}
    assert by_pump[1][1] == 128 and by_pump[1][0] > 0  # fast pump: slowest speed, and still starts late
    assert 128 < by_pump[2][1] < 255 and by_pump[2][0] < 0.1  # slow pump: faster duty, starts at once


def test_measure_speeds_on_the_simulator(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 2.0)  # faster and the slow-downs come too late
    bus = SimBus.with_dispensers(2)
    d = make(bus)
    found = d.measure_speeds([0, 1], speeds=(255, 128), seconds=3.0)
    for i in (0, 1):  # the simulator's pumps: 27 ticks/s at full speed, 38% of that at 128
        assert found[i][255] == pytest.approx(27, rel=0.2)
        assert found[i][128] == pytest.approx(27 * 0.38, rel=0.3)
    assert not any(x.dispensing for x in bus.ports.values())


@pytest.mark.parametrize("mixing", ["off", "together", "pulsed", "matched"])
def test_pour_mixing_pours_exact_totals(mixing):
    bus = SimBus.with_dispensers(3)
    d = make(bus)
    sent = []
    real = d.dispense_ticks
    d.dispense_ticks = lambda i, ticks, speed=255: sent.append((i, ticks)) or real(i, ticks, speed)
    d.pour_ml({0: 90, 1: 30, 2: 45}, mixing=mixing)
    for i, ml in ((0, 90), (1, 30), (2, 45)):
        assert sum(t for j, t in sent if j == i) == int(ml * TICKS_PER_ML) == bus.ports[i].poured_ticks
    bursts = sum(1 for j, _ in sent if j == 1)
    assert bursts == (6 if mixing == "pulsed" else 1)
    assert not any(x.dispensing for x in bus.ports.values())


def test_sim_ignores_dispense_while_running(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 100.0)
    bus = SimBus.with_dispensers(1)
    d = make(bus)
    assert d.dispense_ticks(0, 400)  # 15 s at full speed
    assert d.dispense_ticks(0, 40)  # ACKed, but the firmware ignores it while dispensing
    while d.is_dispensing(0)[0]:
        time.sleep(0.01)
    assert bus.ports[0].poured_ticks == 400


def flaky(monkeypatch, fail_every=2, reason="no ACK", rejected=False):
    """Make every `fail_every`-th packet fail like a garbled relay would."""
    real = Driver._send_once
    calls = {"n": 0}

    def send_once(self, i, body, ack_timeout=None):
        calls["n"] += 1
        if calls["n"] % fail_every == 0:
            self.stats["exchanges"] += 1
            self.stats[reason] += 1
            return False, reason, rejected
        return real(self, i, body, ack_timeout)
    monkeypatch.setattr(Driver, "_send_once", send_once)
    return calls


def test_commtest_counts_failures(monkeypatch, capsys):
    assert main(["--sim", "2", "commtest", "-n", "5"]) == 0
    assert "0 of 30 commands failed" in capsys.readouterr().out

    flaky(monkeypatch)
    assert main(["--sim", "1", "commtest", "-n", "4"]) == 1  # 1 try each: half fail
    out = capsys.readouterr().out
    assert "6 of 12 commands failed" in out and "6  no ACK" in out
    assert main(["--sim", "1", "commtest", "-n", "4", "--retries", "3"]) == 0  # retries hide them
    assert "0 of 12 commands failed" in capsys.readouterr().out


def test_retries_and_error_log(monkeypatch, caplog):
    d = make(SimBus.with_dispensers(1))
    flaky(monkeypatch, fail_every=2)
    assert d.ping(0) and d.ping(0)  # one of the two fails once, then works
    assert d.stats["retried"] == 1 and d.stats["failed"] == 0
    assert d.get_liquid_level(0) >= 0
    flaky(monkeypatch, fail_every=1)  # nothing gets through
    with caplog.at_level(logging.DEBUG, logger="bartendro.hw.driver"):
        assert not d.ping(0)
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1 and "failed 3 time(s), last: no ACK" in errors[0].getMessage()
    assert d.stats["failed"] == 1


def test_start_commands_are_not_sent_twice(monkeypatch):
    bus = SimBus.with_dispensers(1)
    d = make(bus)
    sent = []
    real = Driver._send_once

    def lose_first_ack(self, i, body, ack_timeout=None):
        ok, reason, rejected = real(self, i, body, ack_timeout)  # the dispenser gets it
        if body[1] in (p.TICK_SPEED_DISPENSE, p.TIME_DISPENSE):
            sent.append(body[1])
            if len(sent) == 1:
                self.stats["no ACK"] += 1
                return False, "no ACK", False  # ...but its ACK is lost
        return ok, reason, rejected
    monkeypatch.setattr(Driver, "_send_once", lose_first_ack)
    assert d.dispense_ticks(0, 500)  # the motor runs, so it isn't resent
    assert sent == [p.TICK_SPEED_DISPENSE]
    sent.clear()
    assert not d.dispense_time(0, 100)  # can't ask a timed run: not resent, reported failed
    assert sent == [p.TIME_DISPENSE]


def test_start_commands_are_resent_when_rejected_or_not_running(monkeypatch):
    d = make(SimBus.with_dispensers(1))
    flaky(monkeypatch, fail_every=1, reason="ACK crc fail", rejected=True)
    assert not d.dispense_ticks(0, 50)  # rejected every time: 3 tries, then failed
    assert d.stats["ACK crc fail"] == 3 and d.stats["failed"] == 1


def test_pour_returns_when_each_pump_finished(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 20.0)  # at 1000x both finish before the first poll
    bus = SimBus.with_dispensers(2)
    d = make(bus)
    finished = d.pour_ml({0: 90, 1: 30}, mixing="off")
    assert set(finished) == {0, 1} and 0 < finished[1] < finished[0]  # 30 ml stops before 90 ml


@pytest.mark.parametrize("fails, warns", [(2, False), (40, True)])
def test_status_check_failures_are_quiet_unless_a_pump_stays_silent(monkeypatch, caplog, fails, warns):
    monkeypatch.setattr(SimBus, "time_scale", 1.0)
    monkeypatch.setattr(driver_mod, "STATUS_SILENCE_WARN", 0.3)
    bus = SimBus.with_dispensers(1)
    d = make(bus)
    real = d.is_dispensing
    left = iter(range(fails))
    d.is_dispensing = lambda i: (-1, -1) if next(left, None) is not None else real(i)
    with caplog.at_level(logging.DEBUG, logger="bartendro"):
        d.pour_ml({0: 20}, mixing="off", poll=0.02)
    loud = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert bool(loud) is warns
    if warns:
        assert len(loud) == 1 and "hasn't answered status checks" in loud[0].getMessage()


def test_a_port_that_answers_one_id_query_of_three_is_asked_again():
    class Faint(SimDispenser):
        """The first two id replies it sends while its port is selected are lost."""
        asked = 0

        def hear(self, data):
            out = super().hear(data)
            if data == b"?" and self.bus.selected == 1:
                self.asked += 1
                if self.asked in (1, 2):
                    return b""
            return out

    bus = SimBus({0: SimDispenser(5), 1: Faint(6), 2: SimDispenser(7)})
    d = make(bus)
    assert [(x.port, x.id) for x in d.dispensers] == [(0, 5), (1, 6), (2, 7)]
    assert any("port 1" in line and "short reply" in line for line in d.startup_log)


def test_a_calibration_no_pump_can_have_is_refused():
    bus = SimBus.with_dispensers(2)
    d = make(bus)
    with pytest.raises(DriverError, match="refusing 100 ticks/ml on dispenser #2"):
        d.pour_ml({0: 30, 1: 30}, ticks_per_ml={1: 100})
    assert sum(x.poured_ticks for x in bus.ports.values()) == 0
    d.pour_ml({0: 30}, ticks_per_ml={0: 3.0, 1: 100})  # #2 isn't in this pour
    assert bus.ports[0].poured_ticks == 90
