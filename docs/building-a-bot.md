# Building and repairing a bot: reference data

Lengths, torques and parts for the Bartendro B7 and B15, taken from Party Robotics' 2014
manufacturing documents. Suppliers and part numbers are from then and may be gone.

## Dispenser order

Dispenser #1 has the **shortest cable**: upper right, seen from the wiring side. The rest follow
counter-clockwise. Every dispenser needs a unique ID ([programming-boards.md](programming-boards.md)).

B15 CAT5 cables, one of each (inches): 5, 6, 9, 10, 13, 14, 17, 18, 21, 22, 25, 26, 29, 30, 33.
The side with seven dispensers uses the bottom seven router jacks; the side with eight uses the top eight.

## Tubing (Tygon)

Output tubes, pump to spout:

| Length | B15 pump | B7 pump |
|---|---|---|
| 9-5/8" | 4 | 2 |
| 10-1/4" | 5 | 3 |
| 11-3/4" | 3 | 1 |
| 13-5/16" | 6 | 4 |
| 15" | 2, 12 | 6 |
| 15-7/16" | 11 | 5 |
| 15-7/8" | 13 | 7 |
| 16-11/16" | 7 | |
| 17-1/4" | 10 | |
| 18-1/4" | 14 | |
| 18-3/4" | 1 | |
| 19-3/4" | 9 | |
| 20-7/16" | 8 | |
| 21-1/8" | 15 | |

| Other tubes | Length | B15 | B7 |
|---|---|---|---|
| Input, front (one end cut at 45°) | 22-3/8" | 8 | 4 |
| Input, back (one end cut at 45°) | 21-1/8" | 7 | 3 |
| Level sensor, front | 21-1/8" | 8 | 4 |
| Level sensor, back | 19-3/4" | 7 | 3 |

## Torques

| Where | in-lb |
|---|---|
| Router and Pi board screws | 5 |
| Router standoff nuts | 3 |
| Dispenser to housing | 3 |
| Ethernet socket screws | 3 |
| Power socket screws (easy to over-tighten) | 2 |
| Pump motor to bracket | 4 (another note says 2) |
| Spout bracket to tubing | 5 |
| Long standoff to spout bracket; tee fittings | 4 |
| Tubing separator to long standoff | 3 |

## Easy mistakes

- **The Pi can go onto the router one pin over.** Check that the header and the screw holes line up
  before powering on. A shifted Pi can damage the router.
- **Pump magnets:** the two encoder magnets in the hub go in with **opposite poles** facing out, flush
  with the surface.
- **Motor wires:** red goes to the terminal with the red dot; black goes to position 1 of the plug.
- **Power socket:** too much solder fills the holes the plug's pins need.
- The Wi-Fi dongle went in the Pi's bottom USB port, to clear the housing.

## Parts

| Part | 2014 source |
|---|---|
| Pump | Welco WP11, listed as `WP11-NF1/4xx2-W16-C` (`xx` is the motor type: S, M or L), 3 ml per turn. Measured output differs, so calibrate |
| Encoder magnets, 2 per pump | Neodymium disc, 6 x 3 mm |
| Dispenser O-ring | Square, Buna-N, size -025 |
| Motor plug | Hirose DF3, 2-pin (Digi-Key H2083-ND) |
| Liquid level sensor | MPX5010DP |
| Power supply, 200 W | Adapter Tech STD-24083 |
| Power socket | Kycon KPJX-PM-4S |
| Router power plug | Molex 4-pin (Digi-Key WM3701-ND), crimps WM2501CT-ND |
| Power switch | Cherry SRB22A2FBBNN |
