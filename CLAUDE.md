# VIGIL: rules for AI agents working in this repository

Read this file first, every session. Read DESIGN.md before any change to the app's screens.
Read HANDOVER.md for where the work stands. docs/PILOT.md says what "ready for a test home" means.

## What VIGIL is
Passive fall and health monitoring for older people at home and in assisted living. A camera feeds a
relay box (Raspberry Pi) that streams to VIGIL Cloud (or to a home Jetson); the pipeline detects falls and
tracks each person against their own baseline; families use the iPhone app.

| Part | Where | Runs on | Updates from |
|---|---|---|---|
| iPhone app (React Native 0.74, bare, one App.tsx) | ios-app/ | phones, via TestFlight | built on the Mac by the owner |
| Cloud gateway (Flask) | cloud/gateway/gateway.py | api.vigilhealth.me | `stable` branch, within 10 min |
| Camera pipeline + per-site server | jetson-backend/ (Server.py) | cloud sites and the home Jetson | Jetson: `main` via jetson_update.sh |
| Relay box | relay/ | Raspberry Pi 3 B boxes | `stable` branch, within 15 min |
| Admin CLI | cloud/vigilctl.py | the cloud server | with the cloud |

## Commands
- All fast tests: `bash tests/run_all.sh` (exit code = number of failures). Must pass before any commit.
- App type check: `cd ios-app && npm install --ignore-scripts --legacy-peer-deps && npx tsc --noEmit`
- Secret check: `bash tools/check_secrets.sh` (CI runs all three on every push: .github/workflows/ci.yml)
- Ship main to every box and the cloud: `bash tools/ship.sh` (only after the owner says "ship it")

## Rules that are never broken
1. This repository is public. Never commit the Jetson's real address, the app's real key, personal
   emails, tokens, .env files or databases. App.tsx keeps the placeholders `your-jetson-ip` and
   `YOUR_VIGIL_API_KEY`; deploy.sh puts the real values only into the Mac's copy.
2. Commits are authored as the repository owner (StudDrummer) and carry no AI co-author or session
   lines. Only the owner shows as a contributor.
3. Nothing goes to `stable` without the owner's explicit "ship it" for that change. `main` first.
4. Ask before adding any library or native dependency, and before deleting anything.
5. Never weaken a safety path to make something pass: fall alerts, offline alerts, the privacy lock
   and the box's always-on recovery outrank every other feature.
6. Commands given to the owner say which machine they run on (Mac, Jetson, box over SSH, cloud
   server) and use real values, never placeholders. `sudo` over SSH needs `ssh -t`.

## Fixing a bug (debugging rules)
1. Reproduce it first. Read the crash/issue (vigilctl issues, /triage/issues) and its breadcrumbs.
2. Write a test that fails because of the bug, in tests/. Then fix.
3. Fix the root cause. No silencing with try/catch, default values or optional chaining.
4. Never edit, skip or delete an existing test to make it pass.
5. Smallest diff that fixes it; touch nothing else, and list anything else you noticed at the end.
6. Finish by running `bash tests/run_all.sh` and the type check, and paste the real output.
7. Two failed attempts: stop, write what was learned in HANDOVER.md, start fresh.

## Done means
- Every line of the request was checked, not assumed: main path, errors, empty states, odd input
  (long names, emoji, blank), a small phone. Say exactly what was tested and what could not be.
- Tests and type check pass, secret check is clean, HANDOVER.md is updated.
- Each change carries a marker comment (`FEATURE_NAME_V1: why`) so it can be found and explained later.

## iOS native rules (the app)
- Icons: SF Symbols through `<Sym name=...>` (native view VIGILSymbol); never emoji or drawn icons.
- Sheets: `presentationStyle="pageSheet"` with `<SheetBar>` (Close top left); no custom scrims.
- Results show in place (`toast()`, a button that turns into "Saved"), never a "Saved!" alert.
  Undoable actions offer Undo instead of "Are you sure?". Alerts only for errors that need a decision.
- Haptics (`haptic()`) only on real moments: saved, camera switched, box online, new fall.
- Accessibility: text scales with the iPhone setting (capped), every control is a button with a label,
  targets at least 44 pt, contrast at least 4.5:1, Reduce Motion stops decorative movement.
- No hard-coded widths for layout; colors only from `C` (see DESIGN.md); continuous corners.
- Everything a person sees is plain words for families, not engineers.

## Gotchas (corrected more than once)
- A file copied to the Mac must be verified (md5 or grep) before the owner builds it.
- The Raspberry Pi 3 B only sees 2.4 GHz Wi-Fi. Weak power supplies cause Wi-Fi drops (preflight shows it).
- iOS hotspot joining: never re-ask once joined (JOIN_ONCE_V2); remove a stale configuration first.
- The Jetson runs `main`; the boxes and the cloud run `stable`. A Jetson change is live after jetson_update.sh.
- Bumping the app build: APP_VERSION in App.tsx and CURRENT_PROJECT_VERSION in the Xcode project together.

## Automatic debugging loop (level 3)
App crashes (JavaScript and iOS), errors, "stopped while open", gateway 500s and camera-server 500s
are grouped by root cause in the cloud (ISSUES_V1). See docs/TRIAGE_AGENT.md for how the triage agent
reads them and drafts a failing test plus the smallest fix on an `ai-fix/<issue>` branch for review.
