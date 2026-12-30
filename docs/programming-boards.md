# Programming the router and dispenser boards

How to put firmware on a Bartendro router, mini-router or dispenser board, set a dispenser's ID and
test the result. You only need this for a blank, replaced or misbehaving board: the Pi software
works with boards as they are.

Collected in December 2026 from the instructions, scripts and firmware images Party Robotics and
later owners used between 2013 and 2021, checked against the schematics in `hardware/` and the source
in `firmware/`. **The Linux commands below are adapted from the Windows ones. Reading a board and
writing a dispenser ID were tried on a dispenser (ATmega168P) in December 2026; so was setting a router's
fuses. Writing firmware wasn't.**

## What you need

- An AVR ISP programmer. Everything here assumes a **USBtiny** (`-c usbtiny`).
- `avrdude`: `sudo apt install avrdude`, or on Windows avrdude 6.3 or newer with the USBtiny driver.
  Avoid the old 6.1 build: it mishandles the extended fuse.
- On Linux, permission to use the USBtiny without `sudo` (once, then plug it in again):

  ```bash
  echo 'SUBSYSTEM=="usb", ATTR{idVendor}=="1781", ATTR{idProduct}=="0c9f", MODE="0660", GROUP="plugdev", TAG+="uaccess"' | sudo tee /etc/udev/rules.d/60-usbtiny.rules
  sudo udevadm control --reload-rules
  ```

  To check it: `avrdude -c usbtiny -p m168 -B 8`. "Could not find USBtiny device" or a permission error means the
  programmer isn't reachable; "device signature = 0x000000" means the programmer answers but no board does.
- For dispensers, a pogo-pin adapter for the programming pads.
- A firmware image from [`firmware/prebuilt/`](../firmware/prebuilt/README.md).

The chip is an ATmega168. Boards have either an ATmega168/168A (`-p m168`) or an ATmega168P/168PA
(`-p m168p`), and avrdude stops with a signature error if you name the wrong one. If that happens,
use the other name. Don't force it with `-F`.

## Power and wiring: read this first

The programming header (J1 on all three boards) is the standard 6-pin AVR one:

| Pin | Signal | Pin | Signal |
|---|---|---|---|
| 1 | MISO | 2 | 3.3 V supply |
| 3 | SCK | 4 | MOSI |
| 5 | Reset | 6 | Ground |

- **Take the Raspberry Pi off a router before programming it.** Pin 2 is the same 3.3 V line that
  feeds the Pi's 3.3 V pins, and a programmer that powers the board normally puts 5 V on it. That can
  destroy the Pi.
- **Unplug every dispenser from a router first.** On the 15-port router the programming signals share
  wires with three of the dispenser ports (J5, J6 and J13).
- **A dispenser must not be plugged into anything** while it's programmed.
- **Power the board from one source.** Either the programmer supplies it (the later method), or a
  fixture does.
- The original factory method powered a router through one of its RJ45 ports, with a jumper across
  pins 1 and 2 of the 26-pin Pi header. That joins 3.3 V to 5 V, so it must only ever be done with no
  Pi fitted. **Remove the jumper afterwards**: fitting a Pi with it in place can destroy the Pi.

## Fuses

The same values suit all three boards:

| Fuse | Value | Meaning |
|---|---|---|
| Low | `0xE2` | Internal 8 MHz clock, not divided by 8 |
| High | `0xD7` | Programming stays enabled; the EEPROM (dispenser ID) survives reflashing |
| Extended | `0xF9` | No bootloader; the factory value |

**`0xF9`, `0xFB` or `0x03` for the extended fuse?** The old instructions disagree, but it makes no
difference here. They only differ in the size of a bootloader area that isn't used, and in unused
bits. `0x03` was a workaround for the avrdude 6.1 bug. The one effect: `verify-router.bat` and
`verify-dispenser.bat` expect `0xF9`, so a good board programmed with another value can fail them.

**Use a slow programming clock (`-B 8`) until the fuses are set.** A new chip runs at 1 MHz, and the
programmer must stay under a quarter of that. `-B 4` is right on the limit and `-B 1` is too fast,
which may be why older notes say the same commands "worked half the time".

Don't try other fuse values: some lock the programmer out of the chip.

## Back up the board first

If the board isn't blank, save what's on it. Use `m168p` instead if that's the chip.

```bash
avrdude -c usbtiny -p m168 -B 8 -U flash:r:backup-flash.hex:i -U eeprom:r:backup-eeprom.hex:i -U lfuse:r:-:h -U hfuse:r:-:h -U efuse:r:-:h
```

Write down the three fuse values it prints. The EEPROM holds a dispenser's ID, its running total of
pump turns and its liquid level thresholds.

## Router

Set the fuses, then write the program:

```bash
avrdude -c usbtiny -p m168 -B 8 -U lfuse:w:0xe2:m -U hfuse:w:0xd7:m -U efuse:w:0xf9:m
```

```bash
avrdude -c usbtiny -p m168 -B 8 -U flash:w:firmware/prebuilt/router-20210519.hex:i
```

### A slow (1 MHz) router: set its fuses

Some routers were made without setting the fuses and run at 1 MHz instead of 8. They work, and the Pi
software allows for it ([project-notes.md](project-notes.md#15-port-router-on-real-hardware-2026-12-12)),
but resets are slow and more messages get garbled. **If you can get a programmer to one, fix it.** A low fuse
that reads `0x62` is the sign (on the Pi, a Reset that takes about 17 s). The firmware stays as it is. With the
Pi and every dispenser unplugged, back up the board (above), then:

```bash
avrdude -c usbtiny -p m168p -B 8 -U lfuse:w:0xe2:m -U hfuse:w:0xd7:m
```

Use `-p m168` if avrdude says so. Take the programmer off before fitting the Pi. Done on one router
(ATmega168P, `router-20130601`) on 2026-12-30: both fuses verified, firmware unchanged.

**Mini-router (3 ports):** it depends on the board. The June 2013 design (the one in `hardware/minirouter`) wires its
jacks to the same chip pins as the first three ports of the 15-port router, so it takes a `router-*.hex` image. Party
Robotics' notes say the same and record it working. `mini-router.hex` fits only the first board, from February
2013. Back up a working board before changing it.

## Dispenser

**The image must match the board.** Every dispenser board has a version number wired into it, and
newer firmware checks it at power-on. If it doesn't match, the LEDs turn **solid white** and the
dispenser does nothing.

| Board version | Image |
|---|---|
| 4 | `dispenser-20210519.hex` (newest) or `dispenser-2016-10-11.hex` |
| 3 | `dispenser-rev3.hex` |
| 2 | `dispenser-v2-from-board.hex`, or `dispenser-v2-20130624.hex` (neither tested) |

If you don't know the version, try a version 4 image. Solid white means it needs another one.
Don't try the version 2 images to find out: they don't check the board, and version 3 and 4 boards use other pins.

**The ID** is one byte in the first position of the EEPROM. It can be `01` to `FE` in hexadecimal.
`00` and `FF` (blank) count as no ID and give solid red LEDs. **No two dispensers in a bot may have
the same ID.** Label the board with it.

Fuses, program, then ID (`A5` in this example):

```bash
avrdude -c usbtiny -p m168 -B 8 -U lfuse:w:0xe2:m -U hfuse:w:0xd7:m -U efuse:w:0xf9:m
```

```bash
avrdude -c usbtiny -p m168 -B 8 -U flash:w:firmware/prebuilt/dispenser-20210519.hex:i
```

```bash
avrdude -c usbtiny -p m168 -B 8 -U eeprom:w:0xA5:m
```

To read a dispenser's ID, look at the first value this prints:

```bash
avrdude -c usbtiny -p m168 -B 8 -U eeprom:r:-:h
```

## Windows scripts

[`firmware/windows/`](../firmware/windows/) has the batch files used until 2021, unchanged. Each tries
both chip names. Put them in one folder with `avrdude.exe`, `avrdude.conf`, and the images you want
renamed to `router.hex` and `dispenser.hex`.

| Script | What it does |
|---|---|
| `pgm-router.bat` | Program and fuses for a router |
| `pgm-dispenser.bat` | Asks for the ID, then writes program, fuses and ID |
| `set-dispenser-ID.bat` | Changes only the ID |
| `read-dispenser-ID.bat` | Shows the ID |
| `verify-router.bat`, `verify-dispenser.bat` | Compares program and fuses with the files |

If `pgm-dispenser.bat` fails on a new board, change `-B 4` in it to `-B 8`.

## Testing a dispenser

**Turn the power off before plugging in or unplugging a dispenser.**

With a bot or a bench router and Pi, `bartendro-hw discover` should list the new ID and
`bartendro-hw commtest` should show no failures ([pi-setup.md](pi-setup.md)).

On its own, connected to a 9600 baud, 8N1 serial port at the right signal level:

1. Power up. The LEDs flash a few times, then turn solid blue.
2. Type `!!!`. The dispenser answers "Party Robotics Dispenser at your service!" and starts its idle
   pattern. All four LEDs should show the same color, fading through red, green and blue.
3. `tickdisp 50 255`: the pump turns briefly.
4. `backward`, then `tickdisp 50 255`: it turns the other way for the same time.
5. `help` lists the other commands.

| LEDs | Meaning |
|---|---|
| Solid blue | Waiting for the router |
| Solid red | No valid ID, or the ID was not accepted |
| Solid white | Firmware doesn't match the board version |

## Building the firmware yourself

Needs `gcc-avr`, `avr-libc` and `make`. For example, `make -C firmware/router router.hex`. The
Makefiles' `program` targets differ: the router's expects an AVRISP mkII and doesn't set fuses.
