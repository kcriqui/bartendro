import logging

import pytest

from bartendro.cli import main
from bartendro.hw import protocol as p
from bartendro.hw.driver import TICKS_PER_ML, Driver, DriverError, OverCurrentError, pour_schedule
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


def test_id_zero_is_ignored_and_duplicates_are_dropped():
    bus = SimBus({0: SimDispenser(0), 1: SimDispenser(7), 2: SimDispenser(7), 3: SimDispenser(9)})
    d = make(bus)
    assert [x.id for x in d.dispensers] == [9]
    assert d.id_conflicts == [(7, [1, 2])]
    assert bus.ports[1].id_conflict or bus.ports[2].id_conflict


def test_v2_firmware_has_no_version_reply():
    bus = SimBus.with_dispensers(2, version=2)
    assert make(bus).version == 2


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


def test_stall_stops_the_other_pumps(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 1.0)  # keep the long pour running
    bus = SimBus.with_dispensers(3)
    d = make(bus)
    bus.ports[0].over_current = True
    with pytest.raises(OverCurrentError):
        d.pour_ml({0: 30, 1: 500, 2: 500})
    assert not any(x.dispensing for x in bus.ports.values())


def test_timeout_stops_all_pumps(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 1.0)
    bus = SimBus.with_dispensers(2)
    d = make(bus)
    with pytest.raises(DriverError, match="did not finish"):
        d.pour_ml({0: 500, 1: 500}, timeout=0)
    assert not any(x.dispensing for x in bus.ports.values())


def test_failed_start_stops_pumps_already_running(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 1.0)
    bus = SimBus.with_dispensers(2)
    d = make(bus)
    real = d.dispense_ticks
    monkeypatch.setattr(d, "dispense_ticks", lambda i, *a: False if i == 1 else real(i, *a))
    with pytest.raises(DriverError, match="dispenser #2 failed"):
        d.pour_ml({0: 500, 1: 500})
    assert not bus.ports[0].dispensing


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


@pytest.mark.parametrize("mixing", ["off", "together", "pulsed"])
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
    monkeypatch.setattr(SimBus, "time_scale", 1.0)
    bus = SimBus.with_dispensers(1)
    d = make(bus)
    assert d.dispense_ticks(0, 400)  # 10 s at full speed
    assert d.dispense_ticks(0, 40)  # ACKed, but the firmware ignores it while running
    assert bus.ports[0].poured_ticks == 400
    d.stop(0)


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
