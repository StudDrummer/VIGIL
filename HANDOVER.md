# Handover: where VIGIL stands

Update this file at the end of every working session (goal, state, decisions, next steps, what failed),
so the next session (person or agent) can start from here instead of from memory.

## Goal right now
Pilot-ready for test homes (docs/PILOT.md). Weekend labs: fall_lab (day and night, with video),
identity_lab, pose_compare on the home Jetson; results decide the next pipeline work.

## State (build 18, December 2026)
- App build 18 adds: crash catching for JavaScript and iOS crashes with breadcrumbs and a "what were you
  doing?" sheet (LEVEL3_V1, CRASH_CATCH_V1); SF Symbols (SF_SYMBOLS_V1); native page sheets
  (NATIVE_SHEETS_V1); in-place results and Undo instead of alerts (TOAST_V1, UNDO_CLEAR_V1); haptics on
  real moments (HAPTICS_V1); text size, VoiceOver roles, Reduce Motion (ACCESSIBILITY_V1); cards without
  outlines and continuous corners (NATIVE_LISTS_V1); sign-in remembers the last email (LAST_USED_V1).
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

- Homes (HOMES_V1, on main, not shipped): cameras sharing a home name and an owner are one home.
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

- HOMES_V1 first version shipped 10ba878 on 2026-12-21. Review the same day found and fixed (main, needs
  "ship it"): a copied person showed as "seen" in a room no camera saw them in; a room that did not answer lost its
  alerts from the list; overlapping syncs, merges and a reset camera could be taken for removals. App build 20.
  tests/test_homes_real.py runs Homes against two real camera servers.

- HOME_SYNC_V2 (main, app build 21, not shipped): someone already on two cameras kept two photos and two sets of
  details; now one value per field for the home, the room where it changed wins, first time the largest photo.
  Confirmed face templates are shared (checked against everyone else before learning). /auth/home/<site>/today adds
  minutes over rooms. App: the chosen person stays chosen between rooms, one step to join cameras into a home.
  MUST ship together with the privacy page change (branch home-sharing in the website repo).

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

## Open from the security review (not done yet, need a design decision)
- The setup code does four jobs (claim code, hotspot password, camera password, card) and never
  changes; a removed co-owner could re-claim. Plan: owner-issued single-use invites, rotate on removal.
- One relay key is shared by the box, RTMP publishing and the bathroom sensor. Plan: one key per device.
- /internal/push shares the gateway's threads with live video; move it to its own process.

## Shipped
- 9699be0 (build 18 backend, security fixes, CI) shipped to stable on 2026-12-03 evening; home Jetson
  updated to 9699be0 the same evening.

## Next steps
1. Owner: build 18 on the Mac (files in place, verified by md5), TestFlight, then the phone checks.
2. Owner: `vigilctl triage-token` on the cloud server; give the key to the scheduled triage task.
3. Labs this weekend; send the tarballs and scores.
4. After the labs: native navigation branch; cross-camera combined person metrics; share each person's
   learned face embeddings between cameras of one home (today only the enrolment photo is copied).
5. Owner: "ship it" for the HOMES_V1 fixes, then build 20.

## What failed before (do not repeat)
- Copies to the Mac that did not land: always verify md5 or grep before the owner builds.
- Placeholders taken literally by the owner: give real values and say which machine.
- Re-joining the box's Wi-Fi in a loop caused repeated iOS prompts (fixed by JOIN_ONCE_V2).
- A hotspot test run in the middle of app setup disconnected the phone: never mix the two.
