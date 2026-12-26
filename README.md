# VIGIL — Passive Health Monitoring for Assisted Living

**Rushil Mohan · The Overlake School, Bellevue WA**

[vigilhealth.me](https://vigilhealth.me) · hello@vigilhealth.me

A camera-based system that watches for falls and tracks each resident's
walking, posture and daily routine against their own personal baseline.
Nothing to wear, nothing to press, and no video is ever recorded.

---

## Why

My grandmother's blood sugar ran dangerously high for months before anyone
noticed. Her blurred vision looked like ordinary ageing until a routine
checkup caught it.

Assisted living has the same problem at scale: in a 2022 AHCA/NCAL survey,
63% of assisted living providers reported staffing shortages and 98% had
asked staff to work overtime. A resident may be checked on every few
hours. Gradual change happens in between. VIGIL watches during that gap.

---

## What it measures, and how accurate it is

Every number below was measured against ground truth, not estimated.
Where VIGIL is wrong, the error is stated.

| Measure | Validation method | Result |
|---|---|---|
| Cadence | 60 s walk, steps counted aloud | **−0.4%** (89.6 vs 90 spm) |
| Gait speed | 20 m walked, stopwatch timed | **+10.6%** after per-resident calibration |
| Posture | presence in readings while in view | **6 of 6** |
| Fall detection (v4.2) | staged falls and everyday movements on a mattress | **2/3 falls detected** (chair slump missed), **0/5 false alarms** |
| Fall detection (v4.3) | replayed 12 real alerts from home use | 3 everyday false alarms (bending over, leaning close, sitting on the couch) no longer fire; staged falls still do |
| Fall detection (v4.5, live) | Oct 24 home test, voice-cued, 8 staged falls + 5 everyday movements | **3/8 falls detected** (sideways-left 2/2), **1/5 false alarms** (kneeling) |
| Fall detection (v4.6, replay) | the same Oct 24 recordings replayed through the fixed detector | **14/16 falls**, **1/25 everyday flagged**; replay, not a live result |
| Fall detection (Dec 25, public clips) | 160 clips of 4 people in 3 rooms (GMDCSA24), replayed through the live camera's own steps | **64/68 falls to the floor**, **8/81 ordinary clips flagged** (push-ups, sitting or lying down on the floor). The rules were improved on these same clips, so expect less in a new home |
| Fall detection (Dec 25, the same clips) | falls onto a bed; two clips side by side as "two people" | **0/11** onto a bed alert; **62/68** with a second person in view |
| Fall detection (Dec 24, live) | home labs by day and at night, one person | day **6/9** falls, night **4/7** at first try, before the fixes; 3 of 3 night repeats after them. No full live lab since |
| Identity (v6) | two home sessions, family of four | 9 phantom people in one session, **0** in the next, after adding "Not sure" |
| Facial landmarks | 4 conditions incl. talking control | **90%** detection rate |

**Known limits.** Walking speed is estimated from step rate (cadence x a
height-based step length), so it catches a slower step rate but not shorter
steps, and the absolute value should not be quoted clinically. Fall
detection depends on camera view: falls toward the camera are missed more
often, and a fall that ends on a bed or sofa does not alert. No home outside
the developer's family has tested it yet. Frame rate varies between about 7 and 12 fps. Readings vary between 20-second windows, so VIGIL is reliable
as a trend over days, not as a single measurement. Routine signals
require the camera to be in the resident's own living space.

---

## How it works

The same pipeline runs in one of two places.

```
In the room (Jetson)                     Through VIGIL Cloud (no Jetson in the home)

IP camera ──RTSP──► Jetson Orin Nano     IP camera ──RTSP──► relay box (Raspberry Pi)
                    (~7-12 fps)                                   │ SRT, encrypted
                        │                                         ▼
                        │                              cloud server, one container per camera
                        └──────────────┬──────────────────────────┘
                                       │
           YOLOv8n-pose, 17 keypoints per person
           Gait: heel-strike peak detection, wall-clock intervals
           Falls: torso angle + standing-legs check + furniture zones
           Identity: ByteTrack + DINOv2 appearance fingerprints + memory
                                       │
           Flask REST API ── SQLite (one database per camera)
                                       │
                         gateway: accounts, access, alerts
                                       │
              iOS app (live view, metrics, trends, insights)
              push notifications (Apple Push) and alert emails
```

A separate process handles facial cues in its own virtualenv, so its
dependencies cannot disturb the main pipeline. More detail is in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [cloud/README.md](cloud/README.md)
and [relay/README.md](relay/README.md).

---

## Engineering notes

Several of these were found only by measuring something that looked fine.

**Fall detection.** The original test compared ankle height against a
threshold derived from the ankle-hip distance itself, which reduces
algebraically to `ankle_y > hip_y` — always true. It never detected a
single heel strike. Rebuilt around the bounding box of all confident
keypoints: aspect ratio and height collapse identify a floor posture, and
a required rapid descent distinguishes falling from lying down. Furniture
zones mark beds and sofas, because no speed threshold separates "fell" from
"went to bed".

**Identity, first versions.** Height in pixels varied 34% for one person within a single
appearance — more than the real difference between two siblings. Matching
loosely enough to hold one person merged two; tightly enough to separate
two split one into six. Both were measured. Adding a torso colour
histogram, compared by correlation, separated them: 0.89 same-person
versus −0.08 different-person. Colour fails across clothing changes where
height is stable, so the two signals cover each other.

**Identity, v6.** In daily family use that still failed: VIGIL labelled
the developer as his mother, and once asked "who is this?" 23 times in a
day. A wrong name corrupts two people's baselines, so it is not cosmetic.
Face recognition was rejected at first (biometric templates of vulnerable
adults). Instead, Meta's DINOv2 turns each body crop into a 384-number appearance
fingerprint; each person keeps a memory of up to 80, and every caregiver
confirmation or correction is pinned permanently. The pass mark is learned
from how alike different named people are. When two people fit, VIGIL
shows "Not sure" instead of guessing, and only strong matches or taps
teach it a new look, so one wrong guess cannot snowball. See
`jetson-backend/vigil_reid.py`.

**Identity, v8.** Appearance alone still mixed up family members in
similar clothes, so identity is now one decision from five cues: the
appearance fingerprint, face (OpenCV YuNet + SFace, used only when a face
is clearly visible), body proportions, true height, and walking pattern.
Each cue's score is turned into evidence using distributions learned in
that house: every caregiver correction, confirmation or naming adds
"same" examples for that person and "different" examples against everyone
else, and a cue that does not separate the people in that house is
weighted down. On LFW photos shrunk to room-distance face sizes (32 px
wide), the face cue kept 99% of true matches and let through 1.3% of
different people (`tests/calibrate_face.py`); real rooms will be harder,
so the starting values are deliberately cautious. Face matching was a
deliberate change from v6: templates are numbers, stay with that camera,
are deleted with the person, and face matching can be turned off per
camera (`vigilctl.py edit-camera homeXX --face off`, or `VIGIL_FACE_ID=0`
on a Jetson). One name is never shown on two people; several unidentified
people are shown as "Not sure 1", "Not sure 2" on both the video and the
In view now list. See `jetson-backend/vigil_identity.py`.

**Frame rate.** Profiling showed inference at 36 ms and 211 ms spent
flushing stale RTSP frames. A threaded reader that keeps only the newest
frame took the pipeline from 3.5 to 11.5 fps, which is what made
frame-to-frame tracking viable at all.

**Facial cues.** Detection sat at 0% on full-resolution frames: MediaPipe
downscales its input, so a 60-pixel face becomes about 6 pixels. Cropping
the head from the pose keypoints and upscaling brought it to 90%.

---

## AI Insights

Insights compare each resident against their own baseline and cite what a
pattern is associated with. They never name a condition.

- **Gait speed** vs a 14-day personal baseline, with the published 0.8
  and 1.0 m/s fall-risk cut points shown as context — along with the fact
  that gait speed alone has low discriminative accuracy
- **Health signals** — resting heart rate, HRV, SpO2, respiratory rate,
  sleep and activity, flagged when several deviate together
- **Daily routine** — morning start time and night-time activity
- **Activity pattern** — hourly profile plus unusual days identified by an
  isolation forest trained only on that resident's own history

An earlier version scored 17 conditions using models trained on
synthetically generated data. Every probability came out at the 0.05
floor. It was removed rather than displayed: a health claim whose
methodology cannot be validated should not ship.

---

## Privacy

Video is analysed as it arrives, on the device in the room or, with a
relay box, on the VIGIL cloud server over an encrypted link, and is never
recorded. The app's live view shows a stick figure by default; a caregiver
can open the camera view over an encrypted connection. Only computed
metrics are kept, plus identity templates (numbers, no images): appearance,
body proportions, height, walking pattern and, where it is on, face. They
stay with that camera and are deleted with the person. The camera is fixed
and does not follow anyone. An owner can lock a camera to stick figures only,
every opening of live video is logged, and a person marked away (travelling)
is never given to anyone the camera sees.

---

## Security

A relay box sits in someone else's home, so it is treated as something a
stranger may one day hold. Each box has its own key and can only send video
for its own camera, the code on its card makes one owner once, everyone else
joins with a one-person invite that lasts three days, and one command cuts a
lost box off. What a stolen box can and cannot do, and what is still open, is
written down in [docs/SECURITY.md](docs/SECURITY.md). To report a problem, see
[SECURITY.md](SECURITY.md).

---

## Repository

```
ios-app/          React Native app (TypeScript): App.tsx and the full Xcode project (see ios-app/README.md)
jetson-backend/   camera pipeline, REST API, nightly analysis jobs
cloud/            VIGIL Cloud: gateway, per-camera containers, vigilctl.py, auto-update
relay/            the Raspberry Pi relay box that sits next to a camera
tools/            fall replay and simulation (fall_eval.py, fall_sim.py), ship.sh, weekly_numbers.py
hardware/         printable VIGIL box (Pi 3 and Zero 2 W) and bathroom sensor puck, sensor firmware config
tests/            unit tests, live validation harnesses, labs (see tests/README.md)
docs/             architecture notes
```

`bash tests/run_all.sh` runs every test that needs no camera. The live
harnesses are included deliberately: `test_falls.py`, `test_multiperson.py`
and `test_end_to_end.py` are how the numbers above were produced and can be
re-run to check them.

Two branches matter: `main` is what runs in the developer's home, and
`stable` is what deployed homes pull automatically. `tools/ship.sh` moves a
tested `main` to `stable` and can undo it.

---

## Status

A working prototype, running in the developer's home since late September
2026 and tested on family members only. The iOS app (build 32) is in
TestFlight and includes a clearly labelled demo mode. What has to be true
before a test home gets one is in [docs/PILOT.md](docs/PILOT.md). A bathroom
sensor without a camera (60 GHz radar) is being tested and sends no alerts yet.
Free pilots with adult family homes and families near Bellevue, WA are
planned for 2027.

---

## Open-source software and models used

| Component | Used for |
|---|---|
| [Ultralytics YOLOv8](https://github.com/ultralytics/ultralytics) (pose) + ByteTrack | 17 body keypoints per person; frame-to-frame tracking |
| [Meta DINOv2](https://github.com/facebookresearch/dinov2) ViT-S/14 via PyTorch | appearance fingerprints for telling people apart |
| [Google MediaPipe](https://github.com/google-ai-edge/mediapipe) | eye and jaw openness (fatigue cues) |
| OpenCV, NumPy, SciPy, scikit-learn | video capture, geometry, statistics, isolation forest |
| Flask + SQLite | REST API and database, one per camera |
| MediaMTX, Caddy, Docker | video relay, HTTPS front door and per-camera containers in VIGIL Cloud |
| React Native, TypeScript, react-native-svg, react-native-health | iOS app and Apple HealthKit |

## Use of AI

Claude (Anthropic), including Claude Code, was the main coding assistant
and wrote a large share of this code; it also helped find published
research. Website drafts came from Claude. The developer chose the problem
and architecture, deployed the hardware, ran every validation listed
above, and decided what to keep, change or delete.

---

Not a medical device. VIGIL reports measured changes; it does not
diagnose.
