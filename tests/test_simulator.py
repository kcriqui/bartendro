"""The simulator against the firmware source: each test pins one thing firmware/dispenser/
dispenser.c, firmware/common/serial.c or firmware/router/router.c does, so the simulator can't
drift back to what the driver would like the hardware to do. The comment on each test names the
firmware code it follows. If one of these fails, read the firmware before changing the test."""

import os
import sys
import threading
import time

import pytest

from bartendro.hw import protocol as p
from bartendro.hw import simulator as sim
from bartendro.hw.simulator import BYTE_SECONDS, SimBus, SimDispenser

SCALE = 200.0


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", SCALE)


def pump(dispenser_id=7, **kw) -> SimDispenser:
    d = SimDispenser(dispenser_id, **kw)
    d.hear(b"\xff")  # end of the id phase
    return d


def send(d, ptype, *values) -> bytes:
    return d.hear(p.encode(p.body8(d.id, ptype, *values)))


def dispense(d, ticks, speed=255) -> bytes:
    return d.hear(p.encode(p.body16(d.id, p.TICK_SPEED_DISPENSE, ticks, speed)))


def ask(d, ptype) -> bytes:
    """A query: the reply's 6-byte body. The Pi ACKs the reply with one byte."""
    reply = send(d, ptype)
    assert reply[:4] == b"\x00\x00\xff\xff"  # the ACK twice, then the reply's header
    ack, body = p.decode(reply[4:])
    assert ack == p.ACK_OK and body[1] == ptype
    d.hear(b"\x00")
    return body


def is_dispensing(d) -> tuple[int, int]:
    body = ask(d, p.IS_DISPENSING)
    return body[2], body[3]


def run(pump_seconds: float) -> None:
    time.sleep(pump_seconds / SCALE)


def finish(d) -> None:
    for _ in range(2000):
        if not d.turning:
            return
        time.sleep(0.001)
    raise AssertionError("the pump never stopped")


# ------------------------------------------------------------------ packets

def test_packing_and_crc_match_protocol_py():
    # common/pack7.c and avr-libc's _crc16_update, written twice: here and in protocol.py
    for _ in range(2000):
        raw8, raw10 = os.urandom(8), os.urandom(10)
        assert sim._pack7(raw8) == p.pack_7bit(raw8)
        assert sim._unpack7(raw10) == p.unpack_7bit(raw10)
        assert sim._crc16(raw8) == p.crc16(raw8)


def test_id_phase():
    # address_exchange(): '?' -> the id, 0xFF -> packet mode; nothing else is answered
    d = SimDispenser(0x35)
    assert d.hear(b"???") == b"\x35\x35\x35"
    assert d.hear(p.encode(p.body8(0x35, p.PING))[1:]) == b""  # no header yet: just leaves the id phase
    assert send(d, p.PING) == b"\x00\x00"


def test_an_unprogrammed_id_stops_the_dispenser_for_good():
    # address_exchange(): id 0 or 255 -> red LED and for(;;) with no reset check
    for bad in (0, 255):
        d = SimDispenser(bad)
        assert d.hear(b"?\xff") == b""
        d.reset_line()
        assert d.hear(b"?") == b""


def test_the_first_packet_to_a_dispenser_still_in_the_id_phase_is_lost():
    # the header's first 0xFF ends the id phase, the second starts a header, then data: bad header
    d = SimDispenser(7)
    assert d.hear(p.encode(p.body8(7, p.PING))) == b""  # no NAK either: no packet seen yet
    assert send(d, p.PING) == b"\x00\x00"


def test_ack_is_sent_twice_and_only_by_the_addressed_dispenser():
    # receive_packet(): two serial_tx_nb(ack) loops, inside `p->dest != DEST_BROADCAST && p->dest == id`
    d = pump(7)
    assert send(d, p.PING) == b"\x00\x00"
    assert d.hear(p.encode(p.body8(8, p.PING))) == b""
    assert d.hear(p.encode(p.body8(p.DEST_BROADCAST, p.LED_IDLE))) == b"" and d.led == "idle"


def test_nak_codes():
    d = pump(7)
    frame = bytearray(p.encode(p.body8(7, p.PING)))
    frame[-2] ^= 0x01  # a bit of the CRC: the dest still reads 7
    assert d.hear(bytes(frame)) == bytes([p.ACK_CRC_FAIL] * 2)
    good = p.encode(p.body8(7, p.PING))
    assert d.hear(good[:6] + b"\xff") == bytes([p.ACK_HEADER_IN_PACKET] * 2)
    assert d.hear(b"\xff\x01") == bytes([p.ACK_INVALID_HEADER] * 2)
    assert d.hear(good) == b"\x00\x00"


def test_a_nak_for_a_bad_header_goes_by_the_packet_before():
    # receive_packet() answers `if p->dest == id` with the packet_t of the last packet it unpacked
    d = pump(7)
    assert d.hear(p.encode(p.body8(8, p.PING))) == b""  # for someone else
    assert d.hear(b"\xff\x01") == b""  # so this bad header gets no NAK


def test_a_reply_waits_for_one_byte_from_the_pi():
    # send_packet(): "Wait for the ACK". Without it the next packet's first byte is taken for it.
    d = pump(7)
    assert len(send(d, p.IS_DISPENSING)) == 2 + 12  # reply sent, not ACKed by the Pi
    assert send(d, p.PING) == bytes([p.ACK_INVALID_HEADER] * 2)  # that packet is lost
    assert send(d, p.PING) == b"\x00\x00"


def test_version_reply_and_v2_silence():
    assert ask(pump(7, version=4), p.GET_VERSION)[2] == 4
    assert send(pump(7, version=2), p.GET_VERSION) == b"\x00\x00"  # ACK, no answer


# ------------------------------------------------------------------- motor

def test_a_tick_dispense_stops_itself_at_the_count():
    d = pump()
    dispense(d, 100)
    assert is_dispensing(d) == (1, 0) and d.turning
    finish(d)
    assert d.poured_ticks == 100 and is_dispensing(d) == (0, 0)


def test_speed_zero_stops_the_motor_but_not_the_dispense():
    # set_motor_speed() only writes the PWM duty; g_is_dispensing and the target stay.
    # dispense_ticks(): `if (dispensing || ticks == 0) return;`
    d = pump()
    dispense(d, 400)
    run(2)
    send(d, p.SET_MOTOR_SPEED, 0)
    stopped_at = d.poured_ticks
    assert not d.turning and 0 < stopped_at < 400
    assert is_dispensing(d) == (1, 0)  # "dispensing", with the motor off
    assert dispense(d, 50) == b"\x00\x00"  # ACKed...
    run(5)
    assert d.poured_ticks == stopped_at  # ...and ignored


def test_the_routers_reset_does_not_clear_a_dispense():
    # main()'s loop start clears g_reset, g_current_sense_detected and the direction and stops
    # the motor. g_is_dispensing and g_dispense_target_ticks are RAM it never touches.
    d = pump()
    dispense(d, 400)
    run(2)
    d.reset_line()
    assert not d.turning and d.hear(b"?") == bytes([d.id])  # back in the id phase
    d.hear(b"\xff")
    assert is_dispensing(d) == (1, 0)
    d.power_cycle()  # only this starts from scratch
    d.hear(b"\xff")
    assert is_dispensing(d) == (0, 0)


def test_a_speed_command_finishes_an_interrupted_dispense():
    # the old target is still there: the motor runs to it and then stops itself
    d = pump()
    dispense(d, 400)
    run(2)
    send(d, p.SET_MOTOR_SPEED, 0)
    send(d, p.SET_MOTOR_SPEED, 255, 1)
    finish(d)
    assert d.poured_ticks == 400 and is_dispensing(d) == (0, 0)


def test_a_speed_command_on_an_idle_pump_runs_it_with_no_target():
    d = pump()
    send(d, p.SET_MOTOR_SPEED, 128, 1)
    run(20)
    assert d.turning and d.poured_ticks > 100
    assert is_dispensing(d) == (0, 0)  # is_dispensing() reports the flag, not the motor
    send(d, p.SET_MOTOR_SPEED, 0)
    assert not d.turning


def test_a_speed_change_during_a_dispense_keeps_the_count():
    d = pump()
    dispense(d, 200)
    run(1)
    send(d, p.SET_MOTOR_SPEED, 128, 1)
    finish(d)
    assert d.poured_ticks == 200


def test_pump_speed_follows_the_duty_curve():
    assert sim.duty_fraction(255) == 1.0 and sim.duty_fraction(96) == 0.0
    assert sim.duty_fraction(128) == pytest.approx(0.38) and 0.38 < sim.duty_fraction(160) < 0.66
    d = pump()
    send(d, p.SET_MOTOR_SPEED, 96, 1)  # too little to turn the pump
    run(5)
    assert d.poured_ticks == 0


def test_direction_takes_effect_at_the_next_speed_command():
    # set_motor_direction() only stores it; set_motor_speed() picks the PWM output
    d = pump()
    send(d, p.SET_MOTOR_SPEED, 255, 1)
    send(d, p.SET_MOTOR_DIRECTION, p.MOTOR_DIRECTION_BACKWARD)
    assert d.snapshot()["reverse"] is False
    send(d, p.SET_MOTOR_SPEED, 255, 1)
    assert d.snapshot()["reverse"] is True
    send(d, p.SET_MOTOR_DIRECTION, 7)  # not 0 or 1: ignored
    assert d.direction == p.MOTOR_DIRECTION_BACKWARD
    d.reset_line()
    assert d.direction == p.MOTOR_DIRECTION_FORWARD


def test_a_timed_run_blocks_the_dispenser():
    # run_motor_timed() is a busy loop: nothing is read until it ends. The UART keeps the first
    # two bytes that arrived meanwhile, so the next packet is spoilt too.
    d = pump()
    ack = d.hear(p.encode(p.body32(d.id, p.TIME_DISPENSE, 2000)))
    assert ack == b"\x00\x00" and d.turning
    assert send(d, p.PING) == b""
    run(4)
    assert not d.turning and 40 < d.poured_ticks < 70  # 2 s at ~27 ticks/s
    assert send(d, p.PING)[:1] == bytes([p.ACK_HEADER_IN_PACKET])
    assert send(d, p.PING) == b"\x00\x00"


def test_a_timed_run_is_16_bits_of_milliseconds_and_a_reset_ends_it():
    d = pump()
    d.hear(p.encode(p.body32(d.id, p.TIME_DISPENSE, 65536 + 500)))  # (uint16_t)p.p.uint32 = 500
    run(2)
    assert not d.turning
    d.hear(p.encode(p.body32(d.id, p.TIME_DISPENSE, 60000)))
    assert d.turning
    d.reset_line()  # the loop checks check_reset()
    assert not d.turning and d.hear(b"?") == bytes([d.id])


def test_the_button_runs_the_pump_while_held():
    # idle(): set_motor_speed(255, 1) / (0, 1); idle() only runs while waiting for a packet
    d = SimDispenser(7)
    d.press_button()
    assert not d.turning  # still in the id phase
    d.hear(b"\xff")
    d.press_button()
    assert d.turning
    d.press_button(False)
    assert not d.turning


# ----------------------------------------------------------- current sense

def test_a_jam_stalls_the_dispenser_until_reset():
    # PCINT1_vect: stop, clear the dispense, blink red, g_current_sense_detected = 1.
    # main(): `if (!cs)` in front of the motor and LED commands, except LED_OFF.
    d = pump()
    d.jammed = True
    dispense(d, 100)
    assert is_dispensing(d) == (0, 1) and d.led == "current_sense" and not d.turning
    send(d, p.LED_IDLE)
    assert d.led == "current_sense"
    send(d, p.SET_MOTOR_SPEED, 255, 1)
    send(d, p.SET_MOTOR_DIRECTION, p.MOTOR_DIRECTION_BACKWARD)
    assert not d.duty and d.direction == p.MOTOR_DIRECTION_FORWARD
    send(d, p.LED_OFF)
    assert d.led == "off"
    d.reset_line()
    d.hear(b"\xff")
    assert is_dispensing(d) == (0, 0)  # the flag is cleared; the tube is still blocked
    dispense(d, 100)
    assert is_dispensing(d) == (0, 1)


def test_a_jam_during_a_run_and_current_sense_switched_off():
    d = pump()
    dispense(d, 400)
    run(1)
    d.jammed = True
    assert d.over_current and not d.dispensing
    d = pump()
    d.jammed = True
    send(d, p.SET_MOTOR_SPEED, 255, 0)  # use_current_sense = 0: driven, stuck, never noticed
    run(2)
    assert d.duty == 255 and not d.turning and not d.over_current and d.poured_ticks == 0


# ------------------------------------------------------- levels and counters

def test_the_liquid_level_is_only_measured_when_asked():
    # update_liquid_level() at start-up and on PACKET_UPDATE_LIQUID_LEVEL; get_liquid_level()
    # returns what was measured then
    d = pump(level=200)
    d.level = 50
    assert int.from_bytes(ask(d, p.LIQUID_LEVEL)[2:4], "little") == 200
    d.hear(p.encode(p.body8(p.DEST_BROADCAST, p.UPDATE_LIQUID_LEVEL)))
    assert int.from_bytes(ask(d, p.LIQUID_LEVEL)[2:4], "little") == 50


def test_unprogrammed_thresholds_read_as_the_firmware_defaults():
    # get_liquid_thresholds(): 0 or 0xFFFF in the EEPROM -> 140 / 90
    body = ask(pump(low_threshold=None, out_threshold=None), p.GET_LIQUID_THRESHOLDS)
    assert (int.from_bytes(body[2:4], "little"), int.from_bytes(body[4:6], "little")) == (140, 90)
    d = pump()
    d.hear(p.encode(p.body16(d.id, p.SET_LIQUID_THRESHOLDS, 130, 70)))
    body = ask(d, p.GET_LIQUID_THRESHOLDS)
    assert (int.from_bytes(body[2:4], "little"), int.from_bytes(body[4:6], "little")) == (130, 70)


def test_the_tick_counter_moves_to_the_eeprom_between_runs():
    # flush_saved_tick_count(0) from idle(): only when not dispensing and over 1000 ticks
    d = pump()
    dispense(d, 1200)
    finish(d)
    d.hear(b"")
    assert d.g_ticks == 0 and d.eeprom_ticks == 1200
    assert int.from_bytes(ask(d, p.SAVED_TICK_COUNT)[2:4], "little") == 1200
    send(d, p.RESET_SAVED_TICK_COUNT)
    assert int.from_bytes(ask(d, p.SAVED_TICK_COUNT)[2:4], "little") == 0


def test_a_forced_flush_during_a_dispense_moves_its_target_away():
    # flush_saved_tick_count(1) zeroes g_ticks even while dispensing, but the target was
    # g_ticks + ticks: the pump then runs the old count too. The driver must never broadcast
    # FLUSH_SAVED_TICK_COUNT during a pour.
    d = pump()
    dispense(d, 500)
    finish(d)
    dispense(d, 100)  # target = 600
    d.hear(p.encode(p.body8(p.DEST_BROADCAST, p.FLUSH_SAVED_TICK_COUNT)))
    finish(d)
    assert d.poured_ticks > 500 + 100 + 400


def test_id_conflict_and_comm_test_last_until_a_reset():
    d = pump()
    send(d, p.ID_CONFLICT)
    assert d.id_conflict and send(d, p.PING) == b""
    d.reset_line()
    d.hear(b"\xff")
    assert send(d, p.PING) == b"\x00\x00"
    send(d, p.COMM_TEST)
    assert d.hear(b"abc") == b"abc"  # comm_test() echoes every byte


# --------------------------------------------------------- the bus and router

def test_only_the_selected_port_is_heard_but_every_dispenser_listens():
    bus = SimBus.with_dispensers(2)
    bus.serial.write(b"\xff")
    bus.serial.timeout = 0.2
    bus.router.select(1)
    bus.serial.write(p.encode(p.body8(1, p.LED_CLEAN)))  # to the dispenser on port 0
    assert bus.serial.read(1) == b"" and bus.ports[0].led == "clean"
    bus.router.select(0)
    bus.serial.write(p.encode(p.body8(1, p.PING)))
    assert bus.serial.read(1) == b"\x00"


def test_bytes_take_time_and_a_read_waits_for_its_timeout(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 10.0)
    bus = SimBus.with_dispensers(1)
    bus.serial.write(b"\xff")
    bus.serial.timeout = 0.5
    t0 = time.monotonic()
    bus.serial.write(p.encode(p.body8(1, p.PING)))
    assert bus.serial.read(1) == b"\x00"
    assert time.monotonic() - t0 >= 13 * BYTE_SECONDS / 10  # 12 bytes out, 1 back, at 9600 baud
    t0 = time.monotonic()
    bus.serial.reset_input_buffer()  # drops the second ACK byte if it's there already
    assert bus.serial.read(1) in (b"", b"\x00")
    bus.serial.reset_input_buffer()
    t0 = time.monotonic()
    assert bus.serial.read(1) == b""
    assert time.monotonic() - t0 >= 0.5 / 10


def test_the_routers_reset():
    # router.c main(): setup() selects port 0 and switches sync off, then pulses the reset line
    bus = SimBus.with_dispensers(3)
    bus.serial.write(b"\xff")
    bus.router.select(2)
    bus.router.sync(True)
    bus.router.select(15)  # not a port: the router ignores it
    assert bus.selected == 2
    bus.router.reset()
    assert bus.selected == 0 and not bus.sync_on
    assert all(d.mode == "id" for d in bus.ports.values())


def test_fault_hook():
    bus = SimBus.with_dispensers(1)
    bus.serial.write(b"\xff")
    bus.serial.timeout = 0.2
    ping = p.encode(p.body8(1, p.LED_CLEAN))
    bus.fault = lambda data: "lost"
    bus.serial.write(ping)
    assert bus.serial.read(1) == b"" and bus.ports[0].led == "off"
    bus.fault = lambda data: "no reply"
    bus.serial.write(ping)
    assert bus.serial.read(1) == b"" and bus.ports[0].led == "clean"


def test_a_second_thread_watching_a_pump_does_not_change_what_it_pours():
    # The sim page reads every pump (snapshot) while the pour's thread talks to them. Both bring
    # the tick counter up to now; without the lock the same ticks were counted twice.
    switch = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)  # switch threads as often as possible
    try:
        for _ in range(15):
            d = SimDispenser(5)
            bus = SimBus({0: d})
            bus.time_scale = 200.0
            stop = threading.Event()
            watcher = threading.Thread(target=lambda d=d, stop=stop: [d.snapshot() for _ in iter(stop.is_set, True)])
            watcher.start()
            with d._lock:
                d.target, d.dispensing, d.duty = 500.0, True, 255  # as a tick dispense leaves it
            give_up = time.monotonic() + 5
            while d.dispensing and time.monotonic() < give_up:
                d.poured_ticks  # noqa: B018 - reading it brings the counter up to now
            stop.set()
            watcher.join()
            assert d.total_ticks == pytest.approx(500)
    finally:
        sys.setswitchinterval(switch)
