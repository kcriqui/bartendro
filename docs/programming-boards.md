# Programming the router and dispenser boards

How to put firmware on a Bartendro router, mini-router or dispenser board by hand, give a dispenser its ID, and
test the result. You only need this for a blank, replaced or misbehaving board, or a [slow
router](#a-slow-1-mhz-router-set-its-fuses): the Pi software works with boards as they are.

**What has been tried:** on Linux with avrdude 7.1, in December 2026: reading boards, setting a router's fuses and
writing a dispenser's ID. Writing firmware from Linux hasn't been tried yet. The same commands were used on Windows for
years.

| I want to... | Do |
|---|---|
| Program a router | Steps [1](#1-set-up-your-computer-once), [2](#2-connect-the-board), [3](#3-read-the-board-and-back-it-up), [4](#4-program-a-router) |
| Make a slow router run at full speed | Steps 1, 2, 3, then [set its fuses](#a-slow-1-mhz-router-set-its-fuses) |
| Program a dispenser | Steps 1, 2, 3, [5](#5-program-a-dispenser), [6](#6-test-it) |
| Only change a dispenser's ID | Steps 1, 2, 3, then [the ID](#only-change-the-id) |
| Use the old Windows scripts | [Windows scripts](#windows-scripts) |

## 1. Set up your computer (once)

You need:

- An AVR ISP programmer. Everything here assumes a **USBtiny** (`-c usbtiny`), with a 6-pin plug.
- For dispensers, a pogo-pin adapter: the board has bare pads instead of a header.
- `avrdude`. On Linux: `sudo apt install avrdude`. On Windows: version 6.3 or newer, and the USBtiny driver.
  Avoid the old 6.1 build: it mishandles the extended fuse.
- A copy of this repo. Run the commands from its top folder.

On Linux, allow yourself to use the programmer without `sudo`, then unplug it and plug it in again:

```bash
echo 'SUBSYSTEM=="usb", ATTR{idVendor}=="1781", ATTR{idProduct}=="0c9f", MODE="0660", GROUP="plugdev", TAG+="uaccess"' | sudo tee /etc/udev/rules.d/60-usbtiny.rules
```

```bash
sudo udevadm control --reload-rules
```

## 2. Connect the board

**Getting this wrong can destroy a Raspberry Pi.** Go through the list every time.

1. Turn off the bot's power supply.
2. **Router: take the Raspberry Pi off, and unplug every dispenser.** The programmer normally puts 5 V on the line that
   feeds the Pi's 3.3 V pins. On the 15-port router, three dispenser ports (J5, J6, J13) also share wires with the
   programming header.
3. **Dispenser: unplug its cable.** It must not be plugged into anything.
4. Connect the programmer to J1, the 6-pin header (router) or six pads (dispenser), with pin 1 to pin 1:

   | Pin | Signal | Pin | Signal |
   |---|---|---|---|
   | 1 | MISO | 2 | 3.3 V supply |
   | 3 | SCK | 4 | MOSI |
   | 5 | Reset | 6 | Ground |

5. The programmer powers the board. Don't connect any other supply. (Some USBtiny programmers have a jumper that
   turns this supply on.)

Party Robotics' factory method powered a router through one of its RJ45 ports, with a jumper across pins 1 and 2 of the
26-pin Pi header. Don't do that: the jumper joins 3.3 V to 5 V, and a Pi fitted with it still in place can be destroyed.

## 3. Read the board and back it up

**Find the chip's name.** This only reads:

```bash
avrdude -c usbtiny -p m168p -B 8
```

| It says | Meaning |
|---|---|
| `device signature = 0x1e940b` | Right: use `-p m168p` (ATmega168P or 168PA) |
| `0x1e9406`, or "probably m168" | The other chip: write `-p m168` instead of `-p m168p` **in every command below** (ATmega168 or 168A) |
| `0x000000` | The programmer works but no board answers: check the pogo pins, the plug's direction and the supply jumper |
| Could not find USBtiny device, or a permission error | The computer can't reach the programmer: see step 1 |

`programmer operation not supported` can be ignored. Never use `-F` to force a different chip name.

**Save what's on it**, under a new file name for each board:

```bash
avrdude -c usbtiny -p m168p -B 8 -U flash:r:myboard-flash.hex:i -U eeprom:r:myboard-eeprom.hex:i -U lfuse:r:-:h -U hfuse:r:-:h -U efuse:r:-:h
```

It ends by printing the low, high and extended fuse: write them down. For a dispenser, read the ID too. It's the first
value this prints (`0xff` means none):

```bash
avrdude -c usbtiny -p m168p -B 8 -U eeprom:r:-:h
```

## 4. Program a router

1. **Set the fuses:**

   ```bash
   avrdude -c usbtiny -p m168p -B 8 -U lfuse:w:0xe2:m -U hfuse:w:0xd7:m -U efuse:w:0xf9:m
   ```

2. **Write the firmware:**

   ```bash
   avrdude -c usbtiny -p m168p -B 8 -U flash:w:firmware/prebuilt/router-20210519.hex:i
   ```

3. Each command must end with "verified" lines and no error. If one fails, check the contacts and run it again.
4. **Take the programmer off before fitting the Pi.**
5. Plug in at least one dispenser that works, turn the power on, and run the checks in [step 6](#6-test-it). Move the
   dispenser around, power off each time, to check every port you'll use.

**Mini-router (3 ports):** the same steps and the same `router-*.hex` image, for the June 2013 board (the one in
`hardware/minirouter`). Its jacks use the same chip pins as the first three ports of the 15-port router. Only the first
board, from February 2013, takes `mini-router.hex`. If a mini-router works, keep the backup from step 3 before you
change it.

### A slow (1 MHz) router: set its fuses

Some routers were made without setting the fuses and run at 1 MHz instead of 8. They work, and the Pi
software allows for it ([project-notes.md](project-notes.md#15-port-router-on-real-hardware-2026-12-12)),
but resets are slow and more messages get garbled. **If you can get a programmer to one, fix it.** The sign is a low
fuse that reads `0x62` (on the Pi, a Reset that takes about 17 s). The firmware stays as it is.

After steps 1 to 3:

```bash
avrdude -c usbtiny -p m168p -B 8 -U lfuse:w:0xe2:m -U hfuse:w:0xd7:m
```

Take the programmer off before fitting the Pi. Done on one router on 2026-12-30: both fuses verified, firmware
unchanged.

## 5. Program a dispenser

1. **Choose the image.** It must match the code that three jumper pads on the board give to the firmware (leave them alone).
   **This code isn't the version in the board's name:** V3 boards are strapped as 3 or 4 depending on which RGB LED
   part is fitted, because the two parts have green and blue the other way round.

   | Board code | Image in `firmware/prebuilt/` |
   |---|---|
   | 4 | `dispenser-20210519.hex` (newest) or `dispenser-2016-10-11.hex` |
   | 3 | `dispenser-20210519.hex` (accepts code 3 too, and swaps green and blue to suit) or `dispenser-rev3.hex` |
   | 2 | `dispenser-v2-from-board.hex` or `dispenser-v2-20130624.hex` (neither tested) |

   If you don't know the code, try `dispenser-20210519.hex`. LEDs that turn **solid white** at power-on mean the image
   doesn't match. Don't try the version 2 images to find out: they don't check the board, and boards with code 3 or 4
   use other pins.

2. **Choose an ID**, `01` to `FE` in hexadecimal. **No two dispensers in a bot may have the same one.** `00` and `FF`
   count as no ID.

3. **Set the fuses.** Do this before the firmware: it makes the ID survive later firmware updates.

   ```bash
   avrdude -c usbtiny -p m168p -B 8 -U lfuse:w:0xe2:m -U hfuse:w:0xd7:m -U efuse:w:0xf9:m
   ```

4. **Write the firmware**, with the image you chose:

   ```bash
   avrdude -c usbtiny -p m168p -B 8 -U flash:w:firmware/prebuilt/dispenser-20210519.hex:i
   ```

5. **Write the ID**, here `A5`:

   ```bash
   avrdude -c usbtiny -p m168p -B 8 -U eeprom:w:0xA5:m
   ```

6. Each command must end with "verified" lines and no error. If one fails, check the contacts and run it again.
7. Take the programmer off, label the board with its ID, and [test it](#6-test-it).

### Only change the ID

After steps 1 to 3, run only the ID command above. It leaves the firmware, the running total of pump turns and
the liquid level limits alone.

## 6. Test it

**Always turn the power off before plugging in or unplugging a dispenser.**

At power-on a dispenser flashes quickly, then its LEDs say how it's doing:

| LEDs | Meaning |
|---|---|
| Solid blue | Good: it has an ID and is waiting for the Pi |
| Solid red | No valid ID, or the ID was not accepted |
| Solid white | The firmware doesn't match the board's code |
| Nothing | No power, or no firmware |

**With a router and Pi** (stop the web app first, [pi-setup.md](pi-setup.md)): `bartendro-hw discover` should list the
dispenser with its ID, and `bartendro-hw commtest` should show no failures. Neither runs a pump. Then
`bartendro-hw run 1 2000` runs pump #1 for 2 seconds.

**On its own**, connected to a 9600 baud, 8N1 serial port at the right signal level, with a terminal program:

1. Type `!!!`. The LEDs blink blue, the dispenser answers "Party Robotics Dispenser at your service!" and starts its
   idle pattern: all four LEDs show the same color, fading through red, green and blue. The fading needs the sync clock
   from a router (or a test fixture that makes one) on pin 7 of the jack. Without it the LEDs don't fade.
2. `tickdisp 50 255`: the pump turns briefly.
3. `backward`, then `tickdisp 50 255`: it turns the other way for the same time. (Version 2 boards can't.)
4. `help` lists the other commands.

## About the fuses

The same values suit all three boards:

| Fuse | Value | Factory value | Meaning of the value |
|---|---|---|---|
| Low | `0xE2` | `0x62` | 8 MHz. The factory value gives 1 MHz |
| High | `0xD7` | `0xDF` | The EEPROM (dispenser ID) survives writing new firmware |
| Extended | `0xF9` | `0xF9` | No bootloader |

- **`0xFB` or `0x03` for the extended fuse** are just as good. They differ only in the size of a bootloader area that
  isn't used, and in unused bits. `0x03` was a workaround for the avrdude 6.1 bug.
- **Don't try other values.** Some lock the programmer out of the chip.
- **Keep `-B 8` until the fuses are set.** It sets the programming clock, in microseconds. A new chip runs at 1 MHz and
  needs more than 4. Without `-B`, a USBtiny uses 10, which is also safe.

## If you have older instructions

Several versions of the Party Robotics notes are around. Their fuse values are right, and so is their dispenser test.
Watch out for these:

- They don't say to take the Pi off the router, or to match the image to the board version.
- `-B 0.5` for dispenser firmware is far too fast for a new chip. The default isn't 1 microsecond, as they say.
- Some name the wrong chip (`m168p` under the heading ATmega168). Commands that work on one board and not on the next are
  most likely this, or a poor contact.
- avrdude 6 can ask whether to change a fuse back. Answer `n`. Version 7 doesn't ask.

## Windows scripts

[`firmware/windows/`](../firmware/windows/) has the batch files used until 2021, unchanged. Each tries
both chip names. Put them in one folder with `avrdude.exe`, `avrdude.conf`, and the images you want
renamed to `router.hex` and `dispenser.hex`. Steps 2 and 6 above still apply.

| Script | What it does |
|---|---|
| `pgm-router.bat` | Program and fuses for a router |
| `pgm-dispenser.bat` | Asks for the ID, then writes program, fuses and ID |
| `set-dispenser-ID.bat` | Changes only the ID |
| `read-dispenser-ID.bat` | Shows the ID |
| `verify-router.bat`, `verify-dispenser.bat` | Compares program and fuses with the files |

- If `pgm-dispenser.bat` fails on a new board, change `-B 4` in it to `-B 8`: 4 is right on the limit.
- The verify scripts expect `0xF9` for the extended fuse and a chip that already runs at 8 MHz, so they can fail on a
  board that is fine or only needs its fuses set.

## Building the firmware yourself

Needs `gcc-avr`, `avr-libc` and `make` (`sudo apt install gcc-avr avr-libc`). To build without touching a board, name the file:

```bash
make -C firmware/common clean && make -C firmware/router clean router.hex
```

The same with `dispenser` and `dispenser.hex`.

- **Plain `make` also programs a connected board** (the `program` target comes first), and the makefiles expect different
  programmers. The router's doesn't set fuses.
- The makefiles don't notice changes to `.h` files: clean first, in `firmware/common` too.
- The dispenser source runs on boards with code 3 or 4, like `dispenser-20210519.hex`: it includes the change from upstream's
  branch `dynamic-blue-green-swap` (commit `4bd78bd`, 2021-05-19).
- Checked in December 2026 with avr-gcc 7.3. The dispenser build runs on a V3 board with code 4 (LEDs, communication and pump); the router build runs on a 15-port router (0 of 330 exchanges failed, resets and LED clock right). The router comes out the same size as `router-20210519.hex`
  (912 bytes), and does the same, with small differences in how the compiler arranged it. The dispenser is 10,004
  bytes against 10,132: same texts and board check, but arranged differently throughout.
- Memory: the dispenser uses 794 of the chip's 1,024 bytes of RAM before the stack, so RAM is tighter than program space.
