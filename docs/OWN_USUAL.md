# Your own usual: the camera's new rule (OWN_USUAL_V1)

The owner decided to ship it on 2027-01-01.

## What was wrong
Two rules compared people with "1.5 standard deviations from the average", which ordinary days pass often.
- **Each person** (person_baseline.py, every night at 3): walking speed, steps a minute, posture, asymmetry. It also judged "today" at 3 in
  the morning. Today had hardly begun, was part of its own average, and was cut at midnight UTC, which is the afternoon in California.
- **Everyone at home** (`_check_anomalies` in Server.py): active minutes, share of time active, longest still time. This one sends the text.

## What it does now
- Only finished days, by the clock of the home. The day judged is never part of its own usual.
- Usual is the middle of the 30 days before (7 at least). One odd day does not move it.
- It speaks when one day is far outside usual, or when a whole week differs a little in the same direction.
- A lasting change at home is told once in 14 days, about one person once in 7 days. A very big drop is also told after its first day.
- The home rule still only warns in the worrying direction: less activity, longer without moving.

## Tried on real recorded homes
28 older people living alone, recorded with motion sensors (CASAS, zenodo.org/records/15708568). The limits were set on 14 of them and then
tried once on the other 14, about 44 months. This tests the comparing, not the camera, and nobody wrote down who was ill.

| Other 14 homes | Old rule | New rule |
|---|---|---|
| Texts a month about active minutes | 2.6 | 0.3 |
| Two ordinary weeks with at least one such text | 68% | 9% |
| One hour less activity a day, told within two weeks | 80% | 25% |
| An hour and a half less a day, told within two weeks | 84% | 48% |
| Notices a month about one person's walking speed | 1.6 | 0.2 |
| 0.10 m/s slower, noticed within two weeks (5% when nothing changed) | not measured | 64% |
| 0.15 m/s slower | not measured | 74% |

**The price:** it says less, also when activity really drops. The old rule finds more of those drops mostly because it also texts in 68% of two-week stretches where nothing was changed.
The old walking speed number is for whole days; the live job judged the part of a day described above, which could not be tried.

## Not tested
- Steps a minute, posture, asymmetry, share of time active and longest still time: their limits are first guesses.
- Real camera data. The first month at home should be read next to what really happened.
- Homes with several people: "everyone at home" adds them together, as before.

## Not changed
Fall, stillness, night and offline alerts, the Apple Watch numbers, Insights' limits, and every screen. Insights shows the same average and spread as
before, now only from finished days. The first text about activity now needs 7 days at home instead of 3.
