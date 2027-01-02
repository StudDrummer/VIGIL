# One box: cameras, radars or both (HOME_BRAIN_V1)

One relay box per home. People choose cameras, ceiling radars, or a mix; the same code runs in all three cases.
State on 2027-01-01: everything here ran in **simulation only**, except that usual.py was also tried on public recordings of 28 real homes. No radar that gives positions has been connected, and the camera does not
talk to this code yet. It sends nothing to anyone. Nothing in the app, the cloud, the Jetson or the boxes uses it.

## What each choice gives

| | Cameras only | Radars only | Both |
|---|---|---|---|
| Works today | yes, this is VIGIL now | no: software against a pretend sensor | no |
| Falls | rooms with a camera | rooms with a radar, bathroom included | both, and either one is enough |
| Who it is | by face and looks | only for somebody who lives alone | the camera's name is carried into radar rooms |
| Own usual (pace, visits, sleep) | pace, activity | for somebody living alone | for each person, where a name could be given |
| Breathing at night | no | needs a second kind of radar (raw signal) | the same |
| Cannot | bathroom, or homes that refuse a camera | tell a couple apart | give a heart rate |

## Parts (relay/home/)

| File | Marker | Job |
|---|---|---|
| who.py | WHO_V1 | who is in which room. Keeps several complete stories and gives a name only at 95% or more, otherwise "someone" |
| falls.py | FALLS_V1 | joins what each sensor says about a fall |
| line_up.py | LINE_UP_V1 | finds where the camera's picture lies on the radar's floor, and the delay between the two, while one person walks about |
| usual.py | USUAL_V1 | each person against their own past, each sensor against itself first |
| breath.py | BREATH_V1 | breaths a minute from a raw radar signal, or the reason why not |
| brain.py | HOME_BRAIN_V1 | joins them: `python3 relay/home/brain.py demo`, and `check home.json` |
| sim_*.py | SIM_* | the simulated studies below; each runs by itself |
| real_homes.py | REAL_HOMES_V1 | usual.py on public recordings of real homes |

All of it is Python's standard library, because it runs on the box.

## Rules that are decided

1. A sensor that is sure is enough for an alert. The other one can confirm, never cancel. (Asking both to agree loses falls: see below.)
2. "I do not see anybody" is not evidence against a fall. Only the same person seen upright again is, and only against a doubtful report.
3. Falls are judged before names. If naming breaks, the alert still goes out with "Someone".
4. Radar dots stay on the box. A camera sends the box a name, a spot and "upright or not", never a picture.
5. Walking pace is never used to decide who somebody is: a person who slows down must not turn into their partner.
6. A new or moved sensor starts its own usual, so it does not look like a change in somebody's health.

## Results (SIMULATED unless it says real; homes the code had not seen while it was written)

Names, share of the time in rooms without a camera (sim_who.py, 8 homes of 5 days each):

| Home | Sensors | Right | Wrong | Bathroom visits right / wrong |
|---|---|---|---|---|
| One person | radars only | 91% | 0% | 93% / 0% |
| One person and a daily carer | radars only | 55% | 0% | 55% / 5% |
| Couple | radars only | 0% | 0% | 0% / 0% |
| Couple | camera in living room and kitchen, radars in bedroom and bathroom | 28% | 0% | 65% / 0.3% |
| Couple | the same, and told who sleeps on which side | 87% | 0% | 85% / 0.6% |
| Couple | camera in living room and **hall**, and the sides of the bed | 87% | 0.2% | 93% / 0.1% |
| Family of four | the same | 79% | 0.2% | 90% / 0.1% |

The simple rule "the last name that walked out of the camera's view" was wrong 3 to 12% of the time in the same homes of two or more.
So: **the camera belongs where it sees the doors of the bedroom and bathroom, and the setup should ask for the sides of the bed.**

Whole homes from single radar dots up (sim_home.py --first 8000, 60 homes with radars, 4 h each): 60 of 60 falls in a radar bathroom reported after
80 to 151 s, no other alert. These homes have no pets, no kneeling and no exercise on the floor, so "no other alert" says little about real life. It also
assumes the radar reads heights correctly, which nobody has measured yet. With a radar twice as rough, falls held, but names dropped to about 40% for one
person and 9 to 18% for a couple. Real jitter and real heights are therefore the first things to measure.
The name on a fall alert: for a couple with both sensors 6 right, 4 "someone", 0 wrong in those ten; in 86 earlier homes one was wrong, because the camera
had misnamed two people in a row. An alert therefore says "Someone, most likely Ana," and always the room.

Ways to join two sensors for falls (sim_falls.py; starts from VIGIL's own staged falls, so the ranges are wide):

| Rule | Falls found | Fall-like moments reported a week (of an assumed 20) |
|---|---|---|
| Camera alone | 52% (32 to 67) | 3.4 |
| Radar alone | 73% (43 to 91) | 2.4 |
| Both must agree | 39% (23 to 56) | 0.8 |
| Either one is enough | 84% (66 to 95) | 5.7 |
| falls.py | 92% (83 to 98) | 6.8, of which 5.8 taken back within about a minute because the person got up |

More found also means more false alerts. One a week, the agreed target, is met only by asking both to agree, which
misses most falls; the sensors have to get better first. Neither the 20 nor how often people get up was measured.

Own usual, on **real recorded homes** (real_homes.py; CASAS, Washington State University, CC BY 4.0): 28 older people living alone, motion sensors
and hand-made activity labels, five numbers a day. Limits were set on 14 homes and then tried once on the other 14 (1,515 days):
- 1.2 notices a month, against 8.9 with the rule in person_baseline.py on the same days. That rule was given whole days here;
  live it judges only part of one, and the texts families get come from another rule (_check_anomalies in Server.py), which gave 2.6 a
  month on active minutes alone. Nobody wrote down who was ill, so some may be right.
- A change added to those real days was noticed within two weeks: pace 0.15 m/s slower 73%, 0.10 slower 64%; four more toilet visits a day 67%, two
  more 34%; 1.5 h less in bed 47%; three more times up at night 64%. The same weeks without the change had a notice 5 to 16% of the time.
- A trip of eleven days in another home (milan) was first taken for a change in health, and so were the weeks after it. Such days are now called
  "mostly not seen at home" and not compared (AWAY_V1).
The sensors were not VIGIL's, so this tests the comparing, not the measuring. One of the 14 homes (hh124) has almost no data.

The same rule on pretend people (sim_usual.py, 7 numbers): 2.9 notices a month against 17; pace 0.10 slower 87%, four more toilet visits 98%. Real days
vary more than the pretend ones, so the real numbers are the ones to believe. Replacing the camera by one that reads 15% lower: pace notices in 20%
of homes instead of 17%.

Lining up (sim_line_up.py): after 5 minutes of one person walking about, 12 of 12 rooms, middle error 0.13 m. It refuses after 2 minutes, and when
the person only walked along one line. Breathing (sim_breath.py): 93 to 99 of 100 clear windows answered, all within 2 breaths; with a very weak echo it
almost always says nothing. Two people at one distance fool it, so it is only for one person in the bed.

## Mistakes the simulations found, fixed

- Somebody who fell in a doorway and lay still was taken for somebody who left (room_radar.py).
- One stray reflection at standing height "stood up" a person who had just faded from view on the floor.
- A second person standing close by hid a fall.
- A few stray readings half way up, just as the person faded, cancelled a fall that had been seen for 13 s.
- A brisk walker, or a radar that jumps, became two people.
- The camera's same wrong answer counted as new proof each time two people passed each other.

Each has a test in tests/test_home_brain.py.

## Before it can run in a home

1. Real radar: the two measurements above, then docs/CEILING_RADAR.md's pass marks, unchanged.
2. Camera: how often the name is right, wrong or "not sure" when somebody leaves through a door. `python3 tests/identity_lab.py --doors` measures it: 20 walks.
3. Connect them: person_hook._write_in_view has to write the foot spot and "upright" too; the box has to fetch it. Not built: it touches the live
   camera server, and is only useful once a radar exists.
4. Two weeks recording with alerts off. Then the owner decides.

## Not known yet

- Pets, fans, curtains; two radars in one room; two cameras that see the same spot (they would count one person twice).
- Whether the numbers every file calls "a first guess" are right. They were written before any data and are to be fitted on real recordings.
- Patents: several exist on radar monitoring of people (for example US 11,747,443 and US 2026/0328903). None was checked by a lawyer.
