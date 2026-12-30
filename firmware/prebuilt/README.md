# Ready-made firmware images

Images from Party Robotics and later owners, kept here because the places they came from may disappear.
Instructions: [docs/programming-boards.md](../../docs/programming-boards.md). Source: `firmware/`
(GPL v2, see `COPYING`).

| File | For | Notes |
|---|---|---|
| `router-20261230.hex` | Router (15 ports, and June 2013 mini-routers) | Built from this repo's `router/` source with avr-gcc 7.3. Tested on a 15-port router with one dispenser on the first jack. Not tried on a mini-router |
| `router-20210519.hex` | Router | The last one from the original developers. Built from this repo's `router/router.c`: a rebuild differs only in how the compiler arranged it |
| `router-20130601.hex` | Router, and used on mini-routers | Older source, same commands and timing |
| `mini-router.hex` | First mini-router board (February 2013) **only** | Undated. Later mini-routers take a `router-*.hex` image |
| `dispenser-20261230.hex` | Dispenser, board codes 3 and 4 | Built from this repo's `dispenser/` source with avr-gcc 7.3. Tested on a V3 board with code 4: LEDs, communication, pump. **Not yet tested on code 3** |
| `dispenser-20210519.hex` | Dispenser, board codes 3 and 4 | The last one from the original developers. Matches this repo's `dispenser/` source (texts and board check; not byte for byte) |
| `dispenser-2016-10-11.hex` | Dispenser, board code 4 | Older source, from before code 3 support was added |
| `dispenser-rev3.hex` | Dispenser, board code 3 | |
| `dispenser-v2-from-board.hex` | Dispenser, board version 2 **only** | Read from a version 2 board in December 2026. Probably a slightly later build than the next one. Not tested: that board has a hardware fault |
| `dispenser-v2-20130624.hex` | Dispenser, board version 2 **only** | Was `dispenser_20130624.hex`. Not tested |

Every line's checksum was verified in December 2026. The board codes were read from the images. The code comes from three jumper
pads and isn't the version in the board's name: a V3 board can have code 4.

**The version 2 images don't check which board they are on.** Version 2 boards use the chip's pins differently, so never
put these on a V3 board. They don't answer the "which version" command either; the Python app takes such a
dispenser for a version 2 one and doesn't run it in reverse. The matching source is in this repo's history: commit
`65193cf` (August 2013), or `6f6cfee` (February 2014), which does check the board.

SHA-256:

```
b50958bb4574d6a79df365b66ba4cb59847d062eaebc7c5c75ce1a9adc053ec2  dispenser-2016-10-11.hex
83147e25a8343e787460ef6d5449024ff8ec76deee34cdd5e3b70848763d9576  dispenser-20210519.hex
c0b567ca31bc7aac8ef36d3ff41739a5d9e249e88df567c5236b7646e5f2195e  dispenser-20261230.hex
f12c0681bedddf57b80bf00722a2498fe81473cb05c4b05a7a56df4a5811418b  dispenser-rev3.hex
b1f81679a1efd25191e5438ecd7bdb5270c16ca6af9ecc3a051cdd9bbb24eb50  dispenser-v2-20130624.hex
8b23f2df783526a0be82be71452d5015af24b08fcf6db2897d9ca5a274acbca4  dispenser-v2-from-board.hex
d30319a616ae27ef8460114ab1b40cd49d76d093da4b2d88d5736becc77873b2  mini-router.hex
a49c949f01a64d0f110eaf466f6710c176180a9092a4f9351d7227721a46fb13  router-20130601.hex
988f05209ff8fd0f8aefd331a5b8fe9385ba35a14e0d851a0c0725d319ff57f8  router-20210519.hex
069f2d2742e992f6438784be9d9c1df89e4783cc91a2b49695a048d62e09638b  router-20261230.hex
```
