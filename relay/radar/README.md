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
- `radar_charts.py`: `charts.html`, `chart-*.svg`, `summary.json` and `roommap.txt`, made after every test and by `report`.
- `radar_diagnose.py`: run by hand when `check` says the radar did not keep its settings (RADAR_DIAGNOSE_V1). Not installed by the setup.
- `radar_sim.py`: a pretend sensor for the tests and for rehearsing (`--sim`).

## Rules

- `test` never alerts anyone. Only `live` does.
- Whether a trial was done properly is asked before its result is shown; trials done again are kept with the reason.
- Different rooms, water, heights and settings are never added together. Simulated results are kept apart and labelled.
- `live` keeps a fall it could not send on the card and tries until it gets through. Its heartbeat means the radar
  itself is answering, not only the box.

- `test --pilot` comes first, in a dry room: 4 movements, 4 dummy drops, 4 adult mat falls. It says whether the dummy
  can stand in for a person with this radar. If it cannot, dummy drops are not counted as detections.
- `test --quick` (SHORT_TEST_V1, decided 2026-12-25 before any data): 5 movements and 8 drops, about 10 minutes a room, shower on for
  8 to 11. A drop stops recording 3 s after the radar finds it; a miss keeps its whole 40 s. With `--pilot`: about 7 minutes.
  Short and long tests of one room are never continued as each other. 8 of 8 still only means 68 to 100%.
- The room map rule at the top of `radar_charts.py` was fixed on 2026-12-25, before the sensor arrived. Do not change it after seeing data.

## Height bands (Dec 2026)

The C1001's messages match the MicRadar R60AFD1 module, whose manual documents more than DFRobot does: message 83 0E / 83 8E
gives the number of points and their share at 0-0.5, 0.5-1, 1-1.5 and 1.5-2 m. DFRobot's library reads the same answer as an
x and y position; here the two are told apart by length. NOT confirmed on a real C1001 yet: `check` says whether they arrive,
and everything else works without them. The same manual: 4.9-6 V, at least 200 mA; keep a flat, non-metal cover 2-5 mm from the antenna.

## Known from the maker's code (Dec 2026)

- DFRobot's Raspberry Pi example opens `/dev/ttyAMA0`, which on a Pi 3 is the Bluetooth chip unless Bluetooth is off.
- Its parser drops any message whose length bytes repeat the byte before them, and its angle setting puts part of y where z belongs.
  Neither is used here. The angle is left as the radar has it: mount it flat, facing straight down.
- Settings only count after the radar restarts; it needs about 10 seconds after power-up before it answers.

## Known from the real sensor (2026-12-28, model R60AFD1, firmware SFD1.JQ-01.00.04.00.20240627.008, on home01)

- SLOW_SETTINGS_V1: settings written back to back and followed at once by the restart are answered but lost. With a pause between
  them and time to save, height and fall time are kept.
- `still_s` and `empty_s` were lost once when the restart came 2 to 3 s after them, and kept when it came 10 s after. If a radar does
  forget them, they are written again at every start; no fall depends on them.
- Height bands (83 0E / 83 8E) do arrive on the real C1001. At the start of `check` it may say "went quiet" once: nothing had been asked yet.

## First falls (2026-12-28, home01, living room, dry, 225 cm, one person, no dummy)

- The radar's own alarm found 6 of 8 falls; 0 of 4 movements and 1 empty minute raised none. Recorded as 4 "dummy drops" and 4 mat falls,
  but a person did all 8: corrected with `relabel` (RELABEL_V1), which leaves the recordings alone.
- In both misses the height bands show the person on the floor (93 to 100% of points below 0.5 m), then the points fade to almost none
  within about 5 s. No radar silence and no damaged message was seen; an electrical cause is neither shown nor ruled out.
- LOW_SHARE_V1, an idea made AFTER seeing these 8 falls, so they cannot prove it: "one height report with 10 or more points, 85% or more of
  them below 0.5 m". It fits all 8 falls and none of the 4 movements, but one movement reached 84%. Test it, unchanged, on NEW falls and
  movements before saying anything about it. It alerts nobody. ROOM_MAP_V1 stays as it was fixed.

## The next tests, fixed on 2026-12-28 before any of their data

- CONFIRM_TEST_V1, `test --confirm --water off`: 10 falls by a person, 10 look-alikes and 2 times lying down on purpose, in a fixed mixed
  order, two spots, 30 s each whether found or not, about 25 minutes. Same height and settings as the pilot. It answers whether the radar's
  alarm and LOW_SHARE_V1 (unchanged) hold on new falls, and when a still person fades. The pilot's 8 falls are never added to it.
- ROOM_STATES_V1, `test --room-check --water off`, then `--water on`: the empty bathroom quiet, with the fan, after a flush and with the
  shower, then 5 ordinary movements. Nobody falls and no dummy is needed. The water runs about 7 minutes.
- The rules are written above CONFIRM and ROOM_STATES in vigil_radar.py; results are in newtests.txt and on charts.html.

## What others found (read 2026-12-28)

- A still person on the floor is a known weak spot. Trinh et al., 2026 (https://arxiv.org/abs/2601.17710), BGT60TR13C at 2.5 m, 7 people: found in 82%
  of moments with the maker's method, 92% with theirs, 40% in the worst case. So an alarm must not need the person to stay visible.
- The R60AFD1 manual gives 200 to 300 cm for the ceiling height, 240 by default. 225 is inside it: keep it, so only the falls are new.
- This radar makes a new height report only about every 3 s, however often it is asked. Command 83 13 may change that. Not tried: it would
  also change what LOW_SHARE_V1 sees, so not before CONFIRM_TEST_V1 is done.
