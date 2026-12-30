# Plan: new router and dispenser firmware

Written 2026-12-12. **Deferred** until the app works on a real bot (decided 2026-12-13). The long-term item in [roadmap.md](../roadmap.md). Optional: the
Python 3 app keeps working with every board exactly as it is, and that stays the baseline. This is
for bots whose owners can reflash them.

## Goal

1. **Reliable links:** no garbled packets, no 16 s "router busy" after a reset.
2. **Better pours:** each pump holds a requested flow rate by itself, so matched pours finish
   together exactly, whatever the pump's wear or speed, with a soft start and a gentle stop.
3. **Updates from the Pi:** after one programmer flash per board, later firmware updates go over
   the bot's own bus, without opening the bot.

Old and new firmware must mix on one bot. The app finds out each board's version and uses new
features only where a board has them.

## What's there now

About 1,800 lines of C (avr-gcc), all on ATmega168s:

- `firmware/router/router.c` (260 lines), `firmware/dispenser/` (1,200), `firmware/common/`
  (serial port, packets, CRC; shared by both).
- Both boards have a 6-pin AVR programming header (`AVR_SPI_PRG_6` in `hardware/*/`*.sch).
- The dispensers' Makefile sets the fuses (internal 8 MHz clock); the router's doesn't, so routers
  run at the factory 1 MHz while their code is compiled for 8 MHz
  ([project-notes.md](../project-notes.md#15-port-router-on-real-hardware-2026-12-12)).

**How the router relays serial data.** The Pi's TX comes in on PB1 and the router copies it, in a
pin-change interrupt, to PD1, which goes to every dispenser at once. Each dispenser's TX has its
own pin; the router copies the selected one to PB0, the Pi's RX. The Pi selects a port, resets
the dispensers and switches the LED sync signal over I2C (address 4). The dispenser TX pins are
spread over all three ports and the Pi's lines aren't on the chip's UART, so **the relay has to
stay in software on this board**; it just needs to be fast. At 9600 baud a bit lasts 104 µs:
about 104 instructions at 1 MHz (too tight when both directions are busy, hence the garbled
"???" bursts), 830 at 8 MHz.

**Clock-related side effects of 1 MHz** besides the long reset: the LED sync signal runs 8 times
slower than designed, and the chip's I2C slave is meant to run at no more than 1/16 of its clock
(62.5 kHz at 1 MHz) while the Pi's bus defaults to 100 kHz. Tested 2026-12-13
([project-notes.md](../project-notes.md#15-port-router-on-real-hardware-2026-12-12)): at 100 kHz
the router refuses a write that follows the last one within about 0.25 ms, but the app never
writes that fast, so it isn't a problem in use.

**The dispenser.** It runs a motor at a PWM duty the app chooses (0–255). Ticks from the flow
sensor count down a target, and a current-sense threshold stops a stalled motor. It answers
"still dispensing?" and keeps a tick total in EEPROM. Gear motors don't start below full duty,
pumps differ by about 10%, and the app makes up for both from the Pi: a kick start, measured speed
curves, and slow-downs sent mid-pour (see [architecture.md](../architecture.md)). That costs
packets and timing slack over a 9600 baud bus shared by up to 15 pumps.

## Steps

Each step is useful by itself and can stop there.

### 0. Tools and a backup (nothing written to a board)

- See [programming-boards.md](../programming-boards.md) for wiring, power warnings, fuses and images.
- Install `gcc-avr`, `avr-libc` and `avrdude` on the PC (or the Pi).
- A programmer: a USBasp or USBtiny (the old Makefiles use a USBtiny and an AVRISP mkII), or the
  Pi itself through GPIO pins (avrdude's `linuxgpio`, 6 jumper wires to the header).
- Build the existing firmware unchanged and note its size. That tells how much of the 16 KB is
  left for new features and a bootloader. The `text_interface` debug console could go if space
  is short.
- On the desk router and the bench dispenser: **read back** the fuses and the flash and save both
  (`avrdude -U lfuse:r:... -U flash:r:...`). Expect the router's low fuse to be 0x62 (divide by 8)
  and the dispenser's 0xE2. Every board gets the same backup before anything is written to it.

### 1. Router clock fix (one fuse, no code)

- Write the router's low fuse to 0xE2 (internal 8 MHz, no divide). The firmware in flash stays.
  Back to 0x62 undoes it.
- Measure with `bartendro-hw`: time from reset to dispensers answering (expect about 2 s instead
  of about 16 s), `commtest` error rate without retries (about 3% now), and whether a "???" burst
  comes back clean.
- App: `ROUTER_BUSY_TIME` (17.5 s) stays for routers we can't identify. A config setting (for
  example `router_fast_clock = true`) lets a fixed router skip the long wait until step 4 lets
  the app ask the router itself.

### 2. Dispenser v5

New features, old commands kept as they are (so an old app still works with a v5 board):

- **Rate dispense:** "pour N ticks at R ticks per second". The firmware times the gaps between
  flow-sensor ticks and adjusts the PWM duty to hold R. It kicks the motor at full duty to start
  it, and slows down over the last few ticks so the pour ends softly. No per-pump speed curves
  needed; calibration during cleaning becomes a check rather than a necessity.
- **Start together:** load each pump's pour, then send one broadcast "go" (destination 0xFF
  already exists), so every pump in a drink starts in the same instant.
- **One status reply:** state (idle / pouring / done / stalled / timed out), ticks left and the
  measured rate, replacing several separate polls.
- **Stall detection by ticks:** no tick for a while at high duty means a stall, alongside the
  current sense. Recover by stopping and backing off, without a router reset.
- **LED colors from the Pi** (wanted, 2026-12-30): "show this color" and "fade to this color in N steps" for one
  pump or all, without using up the 32 pattern segments, and a way to free those segments. The bus carries about 80
  packets a second at most (9600 baud, 12 bytes each), so roughly 5 rounds of all 15 pumps a second: fades and
  movement still have to run on the pumps. What today's firmware can already do:
  [project-notes.md](../project-notes.md#dispenser-leds-2026-10-31).
- `GET_VERSION` answers 5. Reverse, LEDs, liquid level and the saved tick count unchanged.

Develop on one bench dispenser. Before any pump runs on it, Kevin's go-ahead, as always. The
Python simulator (`hw/simulator.py`) gets the same v5 behaviour, so the app's tests cover it.

### 3. A bootloader for the dispensers

This is the only way to update a pump through the router: the chip's programming pins aren't on the RJ45 jack, only
serial, a reset signal and the LED clock (which the program reads; that reset isn't the chip's own).

**There is room** (checked 2026-12-30): the chip has 16,384 bytes. With 2,048 for a bootloader, 14,336 are left; the
version 4 images take about 10,100 and `dispenser-rev3.hex` 13,600. Sending 10 KB at 9600 baud takes at least 12 s,
to one pump or, with a broadcast, to all of them at once.

- A small bootloader (1–2 KB at the top of flash, chosen by the BOOTSZ/BOOTRST fuses) that
  listens on the dispenser bus. The app sends "enter bootloader" to one pump by id; that pump
  restarts into its bootloader, and every other pump ignores the update packets (wrong id).
- Pages are CRC-checked and read back. If the new program's checksum is wrong after a failed
  update, the board stays in its bootloader and keeps answering, so the update can simply be
  retried from the Pi. The programming header always remains as the last resort.
- `bartendro-hw flash` updates one pump or all of them, using prebuilt .hex files kept in
  `firmware/`, so owners don't need avr-gcc.
- Putting the bootloader on is the one-time programmer job per board: about 15 header connections
  per bot. Someone with a programmer can do a friend's bot in an evening.
- The router has no UART connection to the Pi, so a router bootloader would have to work over
  I2C. Lower priority: there's one router per bot and its firmware changes rarely.

### 4. Router firmware

- **Non-blocking reset:** pulse the reset line, then keep answering the Pi while the dispensers
  start (a timer instead of `_delay_ms(2000)`). A reset during that time is ignored, not queued.
- **A version over I2C:** an I2C read returns the firmware version. First check on the desk router
  what the old firmware returns to a read (probably the last byte written), so the app can tell
  old from new. With it, the app drops the 17.5 s wait for new routers.
- **A tighter relay:** a fixed polling loop for the two serial directions, with interrupts left for
  I2C only, so the relay's delay is short and constant.
- Implement the router commands that `packet.h` defines but the router ignores (ping, count),
  if the app turns out to need them.

### 5. App support

- The driver records the router's and each dispenser's version (it already does for dispensers)
  and picks per pump: rate dispense on v5, today's speed schedule on v4 and older, in the same
  drink.
- Admin > Dispensers shows the firmware version (already), and offers "update firmware" for
  boards with the bootloader.
- Docs: a "reflashing your bot" guide in `docs/`, with the fuse values, backups and recovery.

## Safety

- Back up the fuses and flash of every board before writing to it.
- Never write fuses that disable the programming interface (SPIEN), the reset pin (RSTDISBL) or
  select an external clock: those can make a board unrecoverable without special equipment. The
  only fuse values used: low 0xE2, high 0xD7 (as the dispensers already have), and the
  bootloader's extended fuse.
- Pumps run on real hardware only with Kevin's go-ahead.
- Routers in the field are never assumed to be fixed: the app keeps working with 1 MHz routers and
  v2–v4 dispensers.

## Open questions

- Which programmer to use (a USBasp is cheap, or the Pi's GPIO pins).
- Whether the boards in the repo's `hardware/` match the router and V3 dispensers on the bots
  (pin map and headers).
