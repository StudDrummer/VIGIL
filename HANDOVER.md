# Handover: where VIGIL stands

Update this file at the end of every working session (goal, state, decisions, next steps, what failed),
so the next session (person or agent) can start from here instead of from memory.

## Goal right now (2026-12-26)
Ready for a two-week run at home, then 1 or 2 homes of people the owner knows in February (docs/PILOT.md). The run starts only
when the MIT THINK application is in (due December 31) and the bathroom sensor works. Target: one false alert a week or fewer.

Live: cloud, home01 and home02 were on 34f1756 (confirmed with `vigilctl.py boxes`); e547e84 went to stable on 2027-01-01 at 4:06 PM
(OWN_USUAL_V1 below, not yet confirmed on the boxes), app build 32 uploaded to TestFlight, the
new website. The boxes are tagged and walled off in Tailscale (docs/SECURITY.md part 2; the policy carries its own tests).

## The camera compares people with their own usual in a new way (OWN_USUAL_V1, 2027-01-01, owner: "ship it")
What changed, the numbers on real homes and what was not tested: docs/OWN_USUAL.md. It goes to stable on its own, without the ten older
changes on main (radar tests, notes), which still wait for their own "ship it". The home Jetson gets it with jetson_update.sh.
- Noticed, not changed: a row of person_baseline.py in person_alerts makes the app open its "New person detected" sheet about somebody who
  already has a name (fetchPersonAlerts in App.tsx takes every alert_type). Night_anamaly.py and the Apple Watch half of _check_anomalies keep
  their 1.5 to 1.8 standard deviations, and /insights its own 1.5 and 2.0.

## A stolen box is worth nothing (shipped to stable 2026-12-26 as 34f1756; app build 32)
Owner's request: someone holding a box must not be able to break into VIGIL. The rules and what is left: docs/SECURITY.md.
- SINGLE_USE_CODE_V1: the card's code makes one owner, once. Everyone else joins with a one-time invite from the app
  (InviteFamily in App.tsx, /auth/site/<id>/invites). Cameras that already have an owner are marked as used on first start.
  Build 31 still shares the card's code, which is now refused with a message saying what to do: ship cloud and build 32 together.
- BOX_KEY_V1: each box makes /var/lib/vigil-relay/box.key and the cloud accepts reports for that camera only with it. Learned the
  first time an updated box reports. Video never depends on it. The radar on the box sends it too: rerun radar_setup.sh on home02.
- SENSOR_KEY_V1, OWN_VIDEO_ONLY_V1 (one reader login per camera; checked against the real mediamtx 1.23.0),
  REVOKE_LIVE_V1 (an open picture ends within 5 s of losing access), ADMIN_LOGIN_V1, BOX_TAG_V1 and LOCK_SSH_V1 (preflight warns).
- vigilctl lost-box, reset-box, release. tests/test_stolen_box.py plays the thief. Found by it: a box reporting a number as its
  code version, or a word as its temperature, stopped the daily admin email for every home.
- Tests changed because the behaviour changed on purpose: where a second person joined with the card's code they now use an invite
  (test_gateway_accounts, test_rooms_privacy, test_site_settings, test_responder, test_apple_push). test_multi_camera_box: two
  pretend cameras had the same card code.
- Running on the live cloud and both real boxes since 2026-12-26. `walled_off.sh` on home01 says WALLED OFF, GitHub
  two-step is on, a first real invite was sent. Not tried yet: lost-box on a real box. Owner still to do: Tapo password.

## One box: cameras, radars or both (2027-01-01, branch only, simulated only)
- HOME_BRAIN_V1, WHO_V1, FALLS_V1, LINE_UP_V1, USUAL_V1, BREATH_V1: relay/home/, docs/ONE_BOX.md, tests/test_home_brain.py. Nothing uses it yet and it
  sends nothing. Owner's vision: people buy cameras, radars or both; the camera's name follows a person into a radar room.
- Wanted by the owner: research, plan, code and simulation first, nothing bought and nobody filmed. The LD6004 is on hold, not approved.
- The whole-home simulation found four ways to miss a fall in room_radar.py; fixed there, with tests.
- DOOR_WALKS_V1: `identity_lab.py --doors`, 20 walks out through a door, mark fixed before any data. Not run yet; order of the labs: docs/LABS.md.
- Next with real data: the radar's jitter and heights, and the camera's names at doorways (docs/ONE_BOX.md, "Before it can run in a home").
- REAL_HOMES_V1: on recordings of 14 real homes not used for tuning, person_baseline.py's rule gave 8.9 notices a month and usual.py 1.2.
  Given whole days; live it judges part of one. Families are texted by another rule, _check_anomalies: 2.6 a month on active minutes alone.
  Since then the camera got its own new rule (OWN_USUAL_V1 above).

## Ceiling radar, one per room, for homes that refuse a camera (2027-01-01, no sensor yet)
- ROOM_RADAR_V1: relay/radar/room_radar.py, docs/CEILING_RADAR.md, tests/test_room_radar.py. New files only; no box, cloud, Jetson or app uses it.
- Owner's reason: many people asked do not want a camera at home. Sensor proposed: Hi-Link LD6004 (positions of up to 3 people, $19).
- Works against a pretend sensor only. Next: order the LD6004, then the tests and pass marks in docs/CEILING_RADAR.md, in order.
- It records and never alerts. The bathroom radar below is unchanged and becomes the comparison for falls.

## Bathroom radar, ready for the sensor (2026-12-25, main only)
- HEIGHTS_V1, RADAR_CHARTS_V1, ROOM_MAP_V1, PILOT_V1: relay/radar/README.md. The Pi downloads this from `main`; the cloud and boxes are not touched.
- SHORT_TEST_V1: `test --quick`, because the owner will not run the shower for 35 minutes. Sensor and wires both arrive 2026-12-27.
  home02 rehearsed 2026-12-25: works, but its power dips and Wi-Fi is -85 dBm: official 5 V 2.5 A supply and move it first.
- Order on the day: check, pilot in a dry room, bathroom with water off, bathroom with water on, copy the results.
- A user on DFRobot's forum got no falls at 2.2 m at full sensitivity, and DFRobot's own test was at 2.7 m: mount it as high as possible.
- 2026-12-28: first real C1001, on home01 (not home02): it answers. It lost settings that were sent too fast before its restart
  (SLOW_SETTINGS_V1, relay/radar/README.md); found with radar_diagnose.py. Confirmed on the real sensor: all settings
  kept, height bands arrive, 0 damaged messages. Dry-room pilot the
  same day: 6 of 8 falls by a person found, no dummy yet; see "First falls" in relay/radar/README.md. Next: a home-made dummy, dry room first.
- CONFIRM_TEST_V1, ROOM_STATES_V1 (2026-12-28, main only): `test --confirm` (new falls against look-alikes, a person only) and
  `test --room-check` (empty bathroom: quiet, fan, flush, shower). Rules fixed before the data; see relay/radar/README.md. Owner runs both
  before MIT THINK is submitted (2026-12-31). Camera fall and names lab: weekend of 2027-01-02, plan at the top of docs/LABS.md.
- Tests: test_radar.py, test_radar_charts.py, test_radar_new_falls.py, test_radar_setup.py (pretend sensor).

## State (2026-12-25, shipped to stable that afternoon)
"Fix everything on the not-perfect-yet list", app build 31. Each item has a marker in the code and a test.
- FALL_FOLLOW_V1, BED_FALL_V1 (activity_monitor.py, tests/test_fall_follow.py). Found by replaying 160 public clips
  (GMDCSA24, MIT licence: 4 people, 3 rooms, 68 falls to the floor, 11 onto a bed, 81 ordinary) through the live camera's own
  steps, with today's model (YOLOv8n). Beds were marked by hand; clips stop right after the fall, so the last posture was held 25 s.
  | | before | now |
  |---|---|---|
  | one person, 10 pictures/s | 58 of 68 | 64 of 68 |
  | a second person in the picture (two clips put side by side) | 31 of 68 | 62 of 68 |
  | cloud camera as it was (newest rules off), 10 / 2 pictures/s | 49 / 47 of 68 | 64 / 55 of 68 |
  | ordinary clips that alerted | 8 of 81 | 8 of 81 (push-ups, sitting or lying down on the floor) |
  | onto a bed | 0 of 11 alerted | 0 of 11 |
  Causes: the tracker renumbers a falling person and with two people the new number started from nothing; clothes on a hook
  took over the memory or held back "went down and disappeared"; someone falling out of bed waited for the 60 s rule; shapes on
  the floor below 0.5 certainty were dropped. The owner's 43 lab clips: unchanged for all five models.
  CAREFUL: the rules were improved on these same clips, so expect less in a new home. "Two people" is made from two videos.
- YOLO11m on the same 160 clips is NOT better than today's YOLOv8n (61 of 68 falls at 6 pictures/s, against 62 at 5 and 64 at 10;
  two people 59 against 62; ordinary alerts 8 against 8; the rules were tuned with YOLOv8n), although it
  won on the owner's 43 lab clips (25 against 24 of 25). It also needs more memory and time. Decision: stay on YOLOv8n.
- START_TIMES_V1: test_switch_model.py failed at random, because restart times were rounded into the future.
- FALL_V5_CLOUD_V1: cloud cameras run the newest fall rules by default. One home: `vigilctl.py edit-camera ID --new-falls off`.
- NIGHT_LOOKS_V1 (vigil_reid.py, person_hook.py, vigil_identity.py, tests/test_night_looks.py): looks in night vision are kept and
  compared separately from daytime looks; a stranger must score much closer at night. Not tried on a live night camera yet.
- CAMERA_SPOT_V1 (camera_spot.py, GET /camera/spot, CameraSetup in App.tsx): the app shows the live picture, says what to change
  about the camera's place and when it is good, then marks furniture. Always skippable. Tried on the four public scenes as filmed
  and with ten deliberate mistakes each. It does not judge mounting height: walking did not reveal it reliably, so that is a tip.
- SPOT_PACE_V1: found by running the real camera program and server on a video: the spot check hung at 98 % on a slow camera, and
  "good" faded back to "walk" after a minute. The screens were also rendered at two phone sizes in a browser (not in the repo).
- FURNITURE_V2: eight kinds plus a name of their own, 12 instead of 6, "nothing to mark" is an answer, floor/rug/hallway refused.
- BUILD_PAUSE_V1: `switch_model.py --pause-camera` gives the engine build all the memory; a system timer also brings the camera back.
- Not seen on a real iPhone yet: the new screens.

## State (2026-12-22)
- Shipped 2026-12-22 evening: everything under "Evening of 2026-12-22", and BACKUP_ROOT_V1. App build 27 is on main.
- What to build next and why, with sources: the owner has the product research file of 2026-12-22 (kept out of this public repo).

### Evening of 2026-12-22 (app build 27): box setup, and one box for several cameras
Setup did not work because the app offered to set up a box for a camera that has none (the home Jetson), so its
Wi-Fi never appeared. Fixed, with what was found on the way:
- SETUP_NOBOX_V1: the cloud says which cameras have no box; the app says so and offers the others.
- SETUP_ONLINE_V1: a box that is already online skips the Wi-Fi steps. "Use it with a new camera" used to take a
  working box off the home Wi-Fi for 15 minutes (its camera was not watching) for nothing.
- SETUP_CODE_V1: the setup code was meant to fill itself in, but that line sat after a return and never ran.
- The app no longer says "Joined" when iOS says so without having joined.
- MULTI_CAM_V1: one box carries up to 4 cameras (its own and three more).
  - The owner picks it in the app (POST /auth/site/<id>/relay/box, kept in site_prefs "box_of").
  - The box's own report is answered with the extra cameras' stream settings ("cameras"); only boxes that report
    version 3 get them. They are kept in /var/lib/vigil-relay/extra_cameras.json for a restart without internet.
  - One worker per camera: own search, own ffmpeg, own report. One failing never stops another; the light shows the worst.
  - Each extra camera is recognised by its Tapo camera account: vigilcam and that camera's own setup code.
  - A camera's own box, if it has one, becomes a spare: it stops sending only while the shared box really sends,
    and takes over by itself within about a minute if that stops.
  - HANDOVER_V1: two boxes sending one camera knock each other off the video server without end (reproduced with two
    box programs). The new box now finds the camera, waits until the old one has stopped, then sends. If it cannot
    send, the camera's own box goes back to work and is left alone for 10 minutes. tests/test_box_handover.py.
  - Each camera still needs its own server container (about 2 CPU cores).
  - Tests: tests/test_multi_camera_box.py (real box and gateway code, stand-in cameras), test_cloud_sites_file.py,
    ios-app/__tests__/BoxSetup.test.tsx. NOT tested yet: a real Pi 3 with two real cameras. Watch Wi-Fi signal,
    temperature and dropped video for a day before relying on it, and try 2 cameras before 3 or 4.
- PARKED_PHONE_V1: home01's box was off the home Wi-Fi for 5 hours on 2026-12-22 with its setup Wi-Fi still visible.
  A phone joined to the setup Wi-Fi kept the box there without end. Now 30 minutes without using the setup page ends
  it, and VIGIL lets go of box Wi-Fi when it opens. This cause fits but was not confirmed on the box (no logs seen).
- TOAST_ABOVE_BAR_V1: messages rested half behind the tab bar. OFFLINE_NOT_CLEAR_V1: Alerts said "All clear" while a
  camera was offline; now it names the room.
- Idea not built: close the setup Wi-Fi early when no phone joins. test_always_on.py fixes it at 15 minutes on purpose.

### 2026-12-24: night lab results and fixes (NIGHT_LAB_V1), app build 29
- Night lab, one person, 12 trials and 3 repeats: ordinary activity left alone 5 of 5, falls 4 of 7 at first try, 5 of 10 with
  repeats. Causes: an old alert was not closed by moving to a chair across the room (2 slides held back); a person lost in the
  dark for 11 to 23 s and found again lying counted as resting (2); lost half way down (1). All fixed; replayed offline.
  The night picture is the deeper problem: while lying, he was found in only 5 to 10 of 30 checks. See the model comparison.
- fall_lab.py --redo repeats only the trials that went wrong. Not yet repeated live.
- CLEAR_UNNAMED_V1: Settings, Camera, People: "Not named yet" with Clear and Undo; POST /persons/unnamed/clear.
- NOT_WATCHING_V1: Today said "Watching. No one in view" while the camera program was frozen; now "Not watching right now".
- The repeat (--redo) that evening: 3 of 3 falls caught live, no duplicates. The name was never shown in the dark (0% right, 0% wrong).
- SEAT_SLIDE_V1, decided: dropping quickly to the floor and staying sitting 15 s KEEPS alerting. Why: on the lab recordings the
  hips went down faster when sitting on purpose than when sliding off the chair, so speed cannot tell them apart; and when a slide
  ends sitting upright, no other rule catches it. A longer wait is not free either: see docs/MODEL_RESEARCH.md.
  Bug found while deciding: at the live speed (about 11 pictures a second) the standing height was forgotten after 8 s, so the 15 s
  never finished (0 of 12 simulated slides reported, now 12 of 12), nor after a long time in a chair. Stress test: 1,786 of 1,800
  falls (1,647 before), ordinary activity left alone 2,277 of 2,400 (2,345 before; all extra ones are briskly sitting on the floor on purpose).
  The lab recordings give the same outcomes as before. The alert now says "went down quickly and is still sitting there".
  Not yet tried live. The app's explanation is in App.tsx but not yet in a build (the owner builds last).
- Same evening, second pass over all 43 recordings and simulated ordinary life at the live speed, near and far:
  - The remembered standing height did not follow someone walking toward the camera (my own first version of SEAT_SLIDE_V1): fixed.
  - HELD_BACK_V1, older: a repeat held back at the same spot still started the 30 s pause, so a real fall soon after was silent.
  - Replayed now: 24 of 25 falls (the one missed was too thinly recorded; it was caught live), ordinary activity left alone 13 of 18.
    The 5: sitting down fast on the floor (2), lying down on the floor on purpose (2), kneeling on the floor for over 20 s (1).
  - No false alert in 372 simulated ordinary scenes (chairs, bending, crouching, kneeling, floor sitting done slowly); sitting on
    the floor fast and staying is one alert.
- POINTS_KEPT_V1: pose_compare.py keeps each model's body points (fall_probes/compare/points, packed with the lab file), so new
  fall rules can be tried on every model offline. Run once on the Jetson: fall_lab.py --compare --night, then --compare.
- Names in the dark: VIGIL answered "Not sure" because clothes and body looked the same for two family members in infrared. Not fixed.
  The odd saved heights (25.0) are stored but not used to recognise anyone.
- The owner does not want another day lab until everything that can be tested without him is done.
- 2026-12-25, after the model comparison (43 clips, 5 models; body points kept, so rules are now tried offline on all of them):
  - HEIGHT_KEPT_V1: standing height was also forgotten after 8 s when judging kneeling, and never known for someone already in a
    chair when VIGIL started. A crouch (hips clearly above the ankles) now gets 20 s, sitting on the floor 15 s.
    Falls caught / ordinary left alone, before -> after: YOLO11m 25/25, 10 -> 14 of 18; today's YOLOv8n 23 -> 24 of 25, 11 -> 13 of 18.
    Still alerting: sitting on the floor fast and staying, lying on the floor to stretch. Long kneeling with the head down may too.
  - Best model: YOLO11m (every fall, day and night; loses the person least). Not proven yet: speed and memory as an engine.
  - SWITCH_MODEL_V1: `python3 ~/VIGIL/tools/switch_model.py` on the Jetson builds, tests, switches and watches it, and goes back by
    itself. `--undo` goes back by hand. POSE_SAFE_V1: the camera program falls back to yolov8n-pose.pt if the chosen model fails.
  - App build 30: wording for "went down quickly and is still sitting there".
- Open: the Tapo camera password was in old camera logs on the Jetson and in lab files: to be changed.

### 2026-12-24: day lab results and fixes (LAB_1224_V1)
- Day lab, one person, 19 trials and 6 repeats: 6 of 9 falls caught, 7 of 10 ordinary activities left alone. All 25 were
  replayed offline through the real alert path with the same outcome as live, then the fixes were replayed the same way
  with the person standing up between trials: 12 of 12 falls caught (8 before), ordinary activity left alone 9 of 13 (7 before).
- Fixed: an open alert held back a real fall although the only person in view had been on their feet elsewhere; a fall
  that ends out of view now alerts after 6 s; time out of view no longer counts as a slow descent; upright on the floor or
  on hands and knees waits 20 s instead of 3 s (still alerts); clothing no longer names someone against their face.
- Still alerts on purpose: lying down on the floor, and dropping quickly to the floor and staying sitting 15 s.
- Not yet on the Jetson or on stable. The night lab checks these fixes live.
- Stress test (about 4,500 made-up situations: camera drop-outs, changing ids, missing points, 3-12 fps, two people): nothing
  worse than before, drop-outs 332 of 360 falls against 321. Old weak spot, unchanged: a slow slide off a chair that ends
  sitting is missed about half the time.
- THRESHOLDS_FAST_V1: the camera program froze for up to 133 s when the first person came into view after a restart, and
  watched nobody meanwhile (found by the night check, located by STUCK_TRACE_V1). It compared every saved look with every
  other because the names were not loaded yet. Same code is in the cloud: ship it with the next "ship it".
- COMPARE_APART_V1: the first comparison with the bigger models ran out of memory on the Jetson (NVML_SUCCESS assert) and
  stopped. Each model now runs in its own process, a failure costs only that model, and finished ones are kept.
- pose_compare now scores clips through the whole alert path, tries yolo11m-pose and yolo26m-pose, and prints "seen falling".

### 2026-12-24: the short lab
- The "alerts cleared" message behind the tab bar was reported again from a phone still on a build before 27 (the screenshot
  measures the old 96 pt position). TOAST_ABOVE_BAR_V1 now has a test for its position and for going away by itself.
- QUICK_LAB_V1 (tests/fall_lab.py --quick, docs/LABS.md): one person alone, hands-free, about 20 min by day and 10 in the
  dark. Rehearsed with stand-ins only (tests/test_lab_rehearsal.py), not yet on the Jetson. No pipeline code changed.
  Left for a day with a second person: two-people trials and telling family members apart.

### Night of 2026-12-22: labs rehearsed
- LAB_REHEARSAL_V1 (tests/test_lab_rehearsal.py) runs both labs start to finish with stand-ins. It found:
  LONG_TRIAL_V1 (the 75 s trial's recording missed its own fall: the camera remembers 40 s), KEEP_RUNS_V1 (a second
  run replaced the first run's scores), NAME_CHECK_V1 (a typed name that differs from the app scored a trial wrong).
- Before the labs, on the Jetson: `git -C ~/VIGIL pull --ff-only`. It brings the lab scripts only; the camera service
  runs its own copy in ~/passive-health-moniter and changes only with jetson_update.sh.

### Morning of 2026-12-22 (app build 24)
App:
- ALERT_WHO_V1: a fall alert put the resident's name on it even when VIGIL did not know who fell, and whole-room
  numbers showed one person's photo. Now a name only when the alert says who or only one person lives there.
- ALERT_DETAILS_V1: "Details" showed raw fields (hip_drop_pct, z_score). Now plain lines.
- ACK_FAIL_V1: a failed "I am checking on them" was silent. Now it says so and the fall stays open.
- PLAIN_ERROR_V1: no status codes or library messages on screen. TAP_AREA_V1: small text buttons get 44 pt.
- WALK_TREND_V1: last 2 weeks of steps per minute against the 4 weeks that ended a month ago, because a rolling
  30-day "usual" moves along with a slow decline and hides it. Uses step rate, not speed: speed is step rate times a
  step length taken from height, so it cannot see shorter steps and a corrected height would look like a change.
  Descriptive only, never a fall prediction. Real walking speed waits for floor calibration (docs/LABS.md).
- SAVE_FAIL_V1: naming, merging or editing a person, and whose watch it is, failed silently. Now they say so and
  the "Who is this?" sheet keeps what was typed.
- LOCAL_DAY_V1: "last 7 days" used UTC days on a person's page (one day short every evening in Seattle).
- Plain words on Settings, Trends and Insights; unused code removed; tests/Alerts, WalkTrend, and the template
  App test, which had never been able to run. CI runs all of ios-app/__tests__.
- NO_TEXTS_V1: no cloud camera ever sent a text message, so the promise is gone from Settings, the older setup
  wizard, the privacy page and the terms (owner's decision, 2026-12-22). send_sms stays in Server.py and does
  nothing without Twilio settings; bring the wording back before turning it on.
- NEARBY_CALL_V1: the number in Settings is now a Call button on a fall when the person has no contact of their own.
  Numbers and names are cleared when the home changes, so one home's neighbour is never offered for another.
- CONFIG_ALWAYS_V1: a home's details loaded only once Apple Health had started. CONFIG_KEEP_V1 (Server.py): saving
  one setting erased the others (choosing a watch erased the emergency number). tests/test_config_keep.py.
- TEST_REMINDER_V1: Settings says when this phone last sent itself a test alert. WELLNESS_WORDS_V1: Insights
  describes changes in plain words and names no medical risk.
- Seen in a browser preview at iPhone SE size (react-native-web, outside the repo), not yet on an iPhone.
- tools/mac_app.sh (MAC_APP_V1): one line on the Mac puts main's App.tsx in place and keeps the Mac's own two lines.
Cloud:
- RESPONDER_V1: when someone taps "I am checking on them" or says how a fall turned out, everyone else on that
  camera gets a push, without names (the website promises that). tests/test_responder.py.
- BACKUP_ROOT_V1 (main, not shipped): the first real backup skipped both cameras' databases (owned by the
  containers). backup.py now runs itself with sudo when it needs to.
- Lab results 2026-12-22, Jetson: overnight 480 min, 0 false alerts, GPU max 50.6 C, no throttling. Speed p95 (limit
  83 ms), today's tracker: yolov8n .pt 47.6, yolov8n engine 41.0, yolo26n engine 38.9, yolo26s engine 44.8. BoT-SORT with
  any engine is about 105-110 (it loads a second model, yolo26n-cls), so it is out with engines; with the .pt it is 53.0.
- DISK_WATCH_V1: disk use of the cloud server is in the daily email. BACKUP_V1: cloud/backup.py, by hand only.

### Before that
- App build 18 to 22: LEVEL3_V1, CRASH_CATCH_V1, SF_SYMBOLS_V1, NATIVE_SHEETS_V1, TOAST_V1, UNDO_CLEAR_V1,
  HAPTICS_V1, ACCESSIBILITY_V1, NATIVE_LISTS_V1, LAST_USED_V1, HOMES_V1, HOME_SYNC_V2, SETTINGS_FREE_V1.
- Cloud: crashes, errors and 500s grouped into issues (ISSUES_V1), /triage/issues for the triage agent,
  issues in the daily digest, `vigilctl issues` and `vigilctl triage-token`.
- Security review fixes (SECURITY_V1): proxy path cleaned before the privacy-lock check; pipeline-only
  routes blocked for family accounts; user tokens no longer forwarded to camera servers; live streams
  capped per account; per-account login limit across addresses; reset codes capped per day; the box's
  setup page answers only phones on its setup Wi-Fi, keeps saved Wi-Fi when a join fails, refuses line
  breaks in the camera account; camera passwords no longer logged; a Jetson with no key set answers
  only itself.
- Repo guardrails: CLAUDE.md, DESIGN.md, docs/PILOT.md, docs/TRIAGE_AGENT.md, .claude/agents/
  (debugger, reviewer), CI on every push (.github/workflows/ci.yml), tools/check_secrets.sh.

- Homes (HOMES_V1, shipped): cameras sharing a home name and an owner are one home.
  Gateway: /auth/home/<site>/sync (people shared across every camera; renames follow; a person removed
  from one room is not put back; runs every 5 min and when a camera joins a home), /auth/home/<site>/alerts
  (one list, each alert with its room), /auth/home/<site>/people (where everyone was last seen),
  /auth/home/<site>/rename; pushes and alert emails say "(room, home)". App: setup starts with "Where is
  this camera?" (home + room), Today shows the home with its rooms and "Where everyone is", Alerts is
  home-wide and each alert is answered on its own camera, the Homes and rooms sheet renames homes, and a
  home picker appears only with two or more homes. tests/test_homes.py.

- Labs upgraded (on main): fall_lab FALL_LAB_V2 (4 new trials, --night, --two-people, --soak, time to first
  alert, duplicates), pose_compare POSE_COMPARE_V2 (many models, engines, p50/p95 ms, leg
  confidence, ID switches, --tracker, --imgsz), tools/export_engines.sh (TensorRT FP16 in ~/vigil-models,
  service untouched), jetson-backend/vigil_botsort.yaml (candidate only). Plan: docs/LABS.md. Research and
  sources: docs/MODEL_RESEARCH.md.

- tests/test_homes_real.py runs Homes against two real camera servers.

- HOME_SYNC_V2 (shipped 449181a with the privacy page): someone already on two cameras kept two photos and two sets of
  details; now one value per field for the home, the room where it changed wins, first time the largest photo.
  Confirmed face templates are shared (checked against everyone else before learning). /auth/home/<site>/today adds
  minutes over rooms. App: the chosen person stays chosen between rooms, one step to join cameras into a home.

- RADAR_V1 (main, new files only; no box, cloud or Jetson runs it until asked): relay/radar/ drives a DFRobot C1001
  fall radar on a box's pins 2, 6, 8, 10, runs a guided bathroom test and reports honest ranges; WIFI_CHECK_V1
  (relay/wifi_check.sh) says why a box's Wi-Fi is weak. Tested against a pretend sensor only: the real one arrives
  2026-12-27. tests/test_radar.py, tests/test_radar_setup.py.

- Shipped 2026-12-23 on the owner's "ship everything" (was branch `after-labs`): SENSOR_OFFLINE_V1 (a room sensor that stops
  reporting is announced like a camera, shown in Homes and rooms, and can be removed; app build 28) and
  STRONGER_WIFI_V1 (a box with weak Wi-Fi moves to a closer access point of the same network, at most once in 6 h).
  The home Jetson is not updated until the labs are done. App build 28 still has to be built on the Mac.

- SETTINGS_FREE_V1 (main, app build 22; its gateway and server parts not shipped): Settings, Camera, "Change your setup"
  reopens each part of setup (home and room, people and details, consent, privacy); a new camera asks which home it is
  in; details can be blanked; phone alerts can be turned off per phone; password and email can be changed (/auth/email,
  code to the new address). Deliberate limits: a camera always keeps one owner. HOME_SYNC_V2 shipped 449181a with the
  privacy page. PRELAB_V1: tools/prelab.sh runs every lab step that needs nobody on camera.

## Decisions
- Dark only (night use beside a sleeping person); Increase Contrast handled by token contrast >= 4.5:1.
- Native navigation (react-native-screens native stack and tabs) is a separate branch after the labs:
  it touches most of App.tsx and adds native dependencies.
- Nothing the triage agent drafts is merged or shipped without the owner.

## Open from the security review (the rest is done: docs/SECURITY.md)
- Second step for admin sign-in; signed updates (today, whoever controls the GitHub account controls every box).
- /internal/push shares the gateway's threads with live video; move it to its own process.
- The setup code is still also the box's setup Wi-Fi password and the Tapo account password (local to the home only).

## Shipped
- 9699be0 2026-12-03 (build 18 backend, security fixes, CI); 10ba878 and 10fd357 2026-12-21 (HOMES_V1 and its
  fixes); 449181a 2026-12-21 (HOME_SYNC_V2); 704019c 2026-12-25; 34f1756 2026-12-26 (undo: `bash tools/ship.sh undo`). The home Jetson runs `main`, last updated to 63ec46e.

## Next steps
1. Owner, before the sensor: home02 on an official 5 V 2.5 A supply and closer to the router (Wi-Fi was -85 dBm).
2. Bathroom sensor arrives 2026-12-27: check, dry room, water off, water on (relay/radar/README.md). No live radar alerts until
   the results have been read.
3. Two-week home run, scored with tools/weekly_numbers.py: at most one false fall alert a week.
4. From 2027-01-18, after the home run and before a box goes to anyone else's home (so nothing changes under the run). In order:
   a. /internal/push in its own process, so a busy live picture can never slow an alert down.
   b. Signed updates: a box installs only what the owner signed, so a stolen GitHub login is not enough.
   c. A second step for the admin sign-in (needs an app build).
   If the run starts late, this moves with it. A few days on home01 and home02 before the February homes.
5. Before money changes hands: YOLOv8 is AGPL-3.0. A closed-source paid product needs an Ultralytics licence, or another model
   (docs/MODEL_RESEARCH.md lists Apache-2.0 ones). An adult family home in Washington must follow WAC 388-76-10725: the resident
   asks and agrees, a roommate agrees in writing, an end date is agreed, and it is reviewed and signed every quarter.
6. Owner decisions still open: talk through the camera, Apple Critical Alerts, "privacy time" the person being watched controls,
   nightly backups and how long to keep them, which licence the code has.
7. Later work: native navigation on its own branch; the unused helpers in
   activity_monitor.py (dedup_persons, smoothed_person_count, select_main_person, px_to_m).

## What failed before (do not repeat)
- Copies to the Mac that did not land: always verify md5 or grep before the owner builds.
- Placeholders taken literally by the owner: give real values and say which machine.
- Re-joining the box's Wi-Fi in a loop caused repeated iOS prompts (fixed by JOIN_ONCE_V2).
- A hotspot test run in the middle of app setup disconnected the phone: never mix the two.
