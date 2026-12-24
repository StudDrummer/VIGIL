# Bathroom radar on a VIGIL box

The DFRobot C1001 (SEN0623) 60 GHz radar on the pins of a Raspberry Pi 3 that is already a VIGIL box.
It never makes an image. The camera software keeps running beside it and is not changed.

| Radar | Pi pin | What it is |
| --- | --- | --- |
| VIN | 2 | 5 V |
| GND | 6 | ground |
| TX | 10 | radar talks, Pi listens (GPIO15) |
| RX | 8 | Pi talks, radar listens (GPIO14) |

![Four wires between the radar and the Pi](wiring.png)

IO1 and IO2 stay empty: the same information arrives over TX. Always unplug the box before touching a wire.

## Files

- `radar_setup.sh`: turns the pins on, once (`--undo` puts everything back; `--live-on` / `--live-off` for real alerts).
- `vigil_radar.py`: `check`, `watch`, `test`, `report`, `live`. Python's standard library only.
- `radar_sim.py`: a pretend sensor for the tests and for rehearsing (`--sim`).

## Rules

- `test` never alerts anyone. Only `live` does.
- Whether a trial was done properly is asked before its result is shown; trials done again are kept with the reason.
- Different rooms, water, heights and settings are never added together. Simulated results are kept apart and labelled.
- `live` keeps a fall it could not send on the card and tries until it gets through. Its heartbeat means the radar
  itself is answering, not only the box.

## Known from the maker's code (Dec 2026)

- DFRobot's Raspberry Pi example opens `/dev/ttyAMA0`, which on a Pi 3 is the Bluetooth chip unless Bluetooth is off.
- Its parser drops any message whose length bytes repeat the byte before them, and its angle setting puts part of y where z belongs.
  Neither is used here. The angle is left as the radar has it: mount it flat, facing straight down.
- Settings only count after the radar restarts; it needs about 10 seconds after power-up before it answers.
