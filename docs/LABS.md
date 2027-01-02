# Weekend labs: what to run, in what order, and what each result decides

Everything runs **on the Jetson** (SSH in, then `tmux new -s lab` so a dropped connection loses nothing;
reattach with `tmux attach -t lab`). First get the newest lab scripts:
`git -C ~/VIGIL pull --ff-only` (this does not touch the camera service). Use a thick mattress or crash pad for every fall.

Why each step exists, with sources: docs/MODEL_RESEARCH.md.

## Weekend of 2027-01-02 and 03: falls and names

Why: the rules fixed since 2026-12-24 (FALL_FOLLOW_V1, SEAT_SLIDE_V1, HEIGHT_KEPT_V1, NIGHT_LOOKS_V1) were only checked on recordings and public
clips. They were also improved on those, so only new trials say how good they are. Two things need a second person: a fall while
someone else moves in the room, and telling family members apart. The model stays YOLOv8n (decided 2026-12-25).

Before: `bash ~/VIGIL/jetson-backend/jetson_update.sh` after the pull, so the Jetson runs the rules being tested, then `fall_lab.py --check`.

| When | Command (Jetson) | Who | Time |
|---|---|---|---|
| Saturday, daylight, first | `python3 ~/VIGIL/tests/identity_lab.py` | the family members it should know | about 20 min |
| Saturday, daylight | `python3 ~/VIGIL/tests/identity_lab.py --doors` | the same two people | about 15 min |
| Saturday, daylight, last | `python3 ~/VIGIL/tests/fall_lab.py --quick` | one person | about 20 min |
| Saturday, dark | `python3 ~/VIGIL/tests/fall_lab.py --quick --night` | one person | about 15 min |
| Saturday night | `python3 ~/VIGIL/tests/fall_lab.py --soak 480` | nobody | overnight |
| Sunday, daylight | `python3 ~/VIGIL/tests/fall_lab.py --video --two-people` | two people | about 45 min |

Names come before falls: `--quick` compares models by itself when it is done, for up to two hours, and that would slow the camera down while
names are being tested. DOOR_WALKS_V1 (`--doors`): 20 walks out through a door, scored at the moment the person leaves the picture. Mark, fixed
before any walk: right on at least 14, wrong on at most 1 (docs/ONE_BOX.md needs this number).

Compare first tries with first tries: day 6 of 9 falls and 7 of 10 ordinary activities on 2026-12-24, night 4 of 7 and 5 of 5. Repeats are
reported apart. Names: right, wrong and unsure for each person, by day and in the dark; a wrong name matters more than an unsure one.

## The short lab, for one person alone (QUICK_LAB_V1)

`python3 ~/VIGIL/tests/fall_lab.py --check`, then `python3 ~/VIGIL/tests/fall_lab.py --quick` (daylight, about 20 minutes),
then `python3 ~/VIGIL/tests/fall_lab.py --quick --night` once it is dark (about 15 minutes). Hands-free: one beep starts a
trial, two beeps end it. It replaces steps 2, 3, 5 and 7 below for one person: the same trials with clips, who VIGIL says
is in view during every trial, a second try of anything it got wrong, and the model comparison by itself afterwards.
The comparison alone, on clips already recorded: `python3 ~/VIGIL/tests/fall_lab.py --compare` (add `--night`).
Send `~/vigil_fall_lab.tar.gz`. Still needs a second person: step 4, and telling two people apart.

## Part A: nobody in front of the camera (PRELAB_V1)

`bash ~/VIGIL/tools/prelab.sh` does all of this in one go, 30-60 minutes unattended, and ends with a list of OK and
FIX lines saved to `~/vigil_prelab.txt`: Jetson and disk check, camera service check, both labs' ready checks, the
TensorRT engines (step 6 below), and the speed of every model with both trackers. Then, overnight or while everyone is
out: `python3 ~/VIGIL/tests/fall_lab.py --soak 480` (step 9). Fall alerts from this camera do not reach phones during it.

## Part B: in front of the camera

Steps 2-5. Steps 7 and 8 then run unattended on the clips. The numbers below are the full reference.

| # | Command (Jetson) | Time | Decides |
|---|---|---|---|
| 1 | `python3 ~/VIGIL/tests/fall_lab.py --check` | 1 min | Nothing runs until every line says OK. Also prints the Jetson's temperature |
| 2 | `python3 ~/VIGIL/tests/fall_lab.py --video` | about 40 min | Today's fall accuracy in daylight: falls caught, false alarms, time to first alert, duplicate alerts (trial fall_stay_down_75s must give exactly one alert), fall-then-get-up |
| 3 | `python3 ~/VIGIL/tests/fall_lab.py --video --night` | about 40 min | The same with the lights off (IR night vision). Night is where pose models are weakest |
| 4 | `python3 ~/VIGIL/tests/fall_lab.py --video --two-people` (optional, needs a second person) | about 45 min | Whether a fall is caught when someone else is moving in the room |
| 5 | `python3 ~/VIGIL/tests/identity_lab.py` | about 20 min | Whether names stay right on each camera |
| 6 | `bash ~/VIGIL/tools/export_engines.sh --with-yolo26` | 20-40 min, unattended | Builds TensorRT FP16 engines of today's model and of YOLO26 n and s, in a separate Python (~/vigil-models). The camera service is not changed. Also prints the JetPack version and power mode |
| 7 | `~/vigil-models/bin/python3 ~/VIGIL/tools/pose_compare.py` | 10-30 min, unattended | Today's model vs its engine vs YOLO26n vs YOLO26s on your own clips from steps 2-4: falls caught, false alarms, p50/p95 ms per frame, leg-point confidence, ID switches, night falls. It names the best candidate only if it misses no fall, adds no false alarm and keeps 12 fps |
| 8 | `~/vigil-models/bin/python3 ~/VIGIL/tools/pose_compare.py --tracker ~/VIGIL/jetson-backend/vigil_botsort.yaml` | 10-30 min, unattended | Whether BoT-SORT keeps one track per person better than today's ByteTrack |
| 9 | `python3 ~/VIGIL/tests/fall_lab.py --soak 120` (overnight is better: `--soak 480`) | 2-8 h, live normally | False alerts per hour of ordinary life, hottest GPU temperature, throttling, any time the camera stopped analysing |

Send back: `~/vigil_fall_lab.tar.gz`, `~/vigil_identity_lab.tar.gz`, and the printed tables from steps 6-8
(copy from the terminal). Video clips stay on the Jetson; delete them afterwards with
`rm -r ~/passive-health-moniter/fall_probes/videos`.

Nothing in these steps changes what the camera service runs. A model or tracker switch happens only
after the numbers are read, by setting `Environment=VIGIL_POSE_MODEL=...` in the camera service.

## After the labs (in order of expected gain, each measured before it ships)
1. Switch to the best engine from step 7 (likely YOLO26s-pose FP16, or YOLO26n-pose if the p95 is tight).
2. Explicit post-fall states: fallen, recovered ("fell and got up", a calmer notice) or long lie; one alert
   per floor episode. The long-lie alert is never held back.
3. A small learned fall model (about 50k parameters on 3 s of keypoints) as a second opinion, shadow-only
   first, trained on the recordings from steps 2-4 plus permissively licensed datasets.
4. Re-ID backbone trained for people (OSNet-AIN or CLIP-ReID) instead of DINOv2, compared offline first.
5. Share each person's face embeddings across the cameras of one home (Homes already shares the people).
6. Floor calibration for walking speed in real metres (tape a 1 m square once per camera).
7. Jetson: 25 W power mode for 24/7 use, temperature logging, a watchdog on the analysis loop.
