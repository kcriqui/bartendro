# Ready-made firmware images

Images from Party Robotics and later owners, kept here because the places they came from may disappear.
Instructions: [docs/programming-boards.md](../../docs/programming-boards.md). Source: `firmware/`
(GPL v2, see `COPYING`).

| File | For | Notes |
|---|---|---|
| `router-20210519.hex` | Router | Newest. Appears to be built from this repo's `router/router.c` (compared by reading the code, not by rebuilding) |
| `router-20130601.hex` | Router, and used on mini-routers | Older source, same commands and timing |
| `mini-router.hex` | Mini-router | Undated; came with Party Robotics' original files |
| `dispenser-20210519.hex` | Dispenser, board version 4 | Newest. Not confirmed identical to this repo's source |
| `dispenser-2016-10-11.hex` | Dispenser, board version 4 | Same date as the last change to `dispenser.c` |
| `dispenser-rev3.hex` | Dispenser, board version 3 | |

Every line's checksum was verified in December 2026. The board versions were read from the images.

SHA-256:

```
b50958bb4574d6a79df365b66ba4cb59847d062eaebc7c5c75ce1a9adc053ec2  dispenser-2016-10-11.hex
83147e25a8343e787460ef6d5449024ff8ec76deee34cdd5e3b70848763d9576  dispenser-20210519.hex
f12c0681bedddf57b80bf00722a2498fe81473cb05c4b05a7a56df4a5811418b  dispenser-rev3.hex
d30319a616ae27ef8460114ab1b40cd49d76d093da4b2d88d5736becc77873b2  mini-router.hex
a49c949f01a64d0f110eaf466f6710c176180a9092a4f9351d7227721a46fb13  router-20130601.hex
988f05209ff8fd0f8aefd331a5b8fe9385ba35a14e0d851a0c0725d319ff57f8  router-20210519.hex
```
