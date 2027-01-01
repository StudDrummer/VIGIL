# Ceiling radar: VIGIL for a room without a camera (ROOM_RADAR_V1)

One radar on the ceiling of each room, for homes that do not want a camera. It is an addition to the camera, not a replacement.
How radars and cameras work together in one home: docs/ONE_BOX.md.
State on 2027-01-01: the software runs against a pretend sensor. No real LD6004 has been connected. It alerts nobody.

## What it does and does not do

- Does: how many people (up to 3) and where, bed / toilet / chair visits, walks and their pace, time moving, long stillness,
  a possible fall, and each day against the room's own usual days.
- Does not: names, faces, pictures, posture score, heart rate. Personal numbers are kept only while exactly one person is there.
- The bathroom radar (relay/radar/vigil_radar.py, a DFRobot C1001) stays what it is: fall or no fall, no positions for several people.

## Parts for the first test

- Hi-Link HLK-LD6004 and a 3.3 V USB serial adapter. Radar TX to adapter RX, radar RX to adapter TX, grounds together. OUT stays empty.
- Its own 3.3 V supply of at least 1 A (the manual allows 3.1 to 3.5 V). Never 5 V, and not the Pi's 3.3 V pin. Unplug before touching a wire.
- Flat on the ceiling near the middle of the room, antenna side down.

## Commands

Any computer with Python: `python3 relay/radar/room_radar.py demo` plays a pretend room and draws its map.

On the machine the radar is plugged into, in this order (the numbers here are an example room, 4 by 3.5 m):

    python3 relay/radar/room_radar.py room --size 4x3.5 --at 2,1.75 --mount 244
    python3 relay/radar/room_radar.py zone bed 0,0,2,1.5
    python3 relay/radar/room_radar.py zone door 3.2,2.7,4,3.5
    python3 relay/radar/room_radar.py check
    python3 relay/radar/room_radar.py axes
    python3 relay/radar/room_radar.py watch
    python3 relay/radar/room_radar.py run
    python3 relay/radar/room_radar.py report

Everything is measured in meters from one corner, seen from above: across, then along. Results stay in relay/radar/results/rooms,
which git ignores.

## Pass marks, written before any data (proposed, do not move them after seeing results)

| Test | Pass |
| --- | --- |
| 20 taped spots | middle error 0.4 m or less, 18 of 20 within 0.6 m |
| 1, 2 and 3 people 10 min each; one still for 30 min; empty with a fan 2 h | right count 90% of the time, nobody in the empty room |
| 30 walks timed from video | middle error 0.05 m/s or less |
| 30 staged mat falls and 30 look-alikes, C1001 beside it | at least 27 found, at most 1 look-alike called a fall |
| Two weeks at home, alerting nobody | one false possible fall a week or fewer, 80% of each day covered |

If the first two fail, change the sensor (TI IWR6843AOP), not the marks.

## The room's own usual

At least 7 past days with 80% covered, at most 30. The day being judged is never part of its own usual. One day is "unusual" at 3.5
usual spreads (median and MAD); three days on the same side, their middle one 2 spreads away, is "a change". In a simulation (pace varying
0.04 m/s a day, 30 past days) about 1 ordinary day in 200 was marked, and 0.1 m/s slower was found within 14 days 93% of the time.

## Not known yet

- Which axis of the LD6004 points down on a ceiling: `axes` measures it. Whether its heights are good enough to tell lying from sitting.
- Whether two 60 GHz radars in one room disturb each other. What pets, fans and curtains look like to it.
- Whether the module may be sold in a product in the US (no FCC certificate found).
- Nothing is sent to the cloud or the app yet: /sensor/event only takes fall, clear and heartbeat.
