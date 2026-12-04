# The automatic debugging loop (level 3)

```
 iPhone app                     VIGIL Cloud                         Triage agent (daily)              Owner
 ----------                     -----------                         --------------------              -----
 JS crash, iOS crash,   --->   /feedback: grouped by root    --->   reads the top new issue    --->   reviews the
 error, "stopped while          cause (ISSUES_V1), counted          reproduces it, writes a           ai-fix/ branch,
 open", with the last 40        by people, emailed when new;        failing test, makes the           says "ship it"
 steps (breadcrumbs);           gateway 500s and camera-server      smallest fix, runs every
 asks "what were you            500s become issues too;             test, pushes ai-fix/<issue>,
 doing?" after a crash          8 am digest ranks them              marks the issue "drafted"
```

Nothing the agent does reaches a family by itself: it never pushes to `main` or `stable`, never merges,
and never ships. A person reviews every drafted fix.

## One-time setup (owner)
1. On the cloud server: `python3 vigilctl.py triage-token` prints a key once (starts with `vt_`).
2. Give that key to the scheduled triage task (it is kept only in the task's prompt, never in git).
3. Check by hand: `VIGIL_TRIAGE_TOKEN=vt_... python3 tools/triage/issues.py list`

## The agent's procedure (the scheduled task follows this exactly)
1. Clone the repo, read CLAUDE.md, HANDOVER.md, DESIGN.md.
2. `python3 tools/triage/issues.py list` and pick the issue with the most people that is `open`
   (skip kinds `report` unless they carry errors; skip anything marked drafted, fixed or ignored).
   If nothing is open, report "no open issues" and stop.
3. `python3 tools/triage/issues.py show <issue>`: read the error, the stack frames, the breadcrumbs
   (what the person did just before), the app version, the box state and any note the person wrote.
4. Find the code: the frame names are App.tsx functions (or gateway.py / Server.py line numbers for
   server issues). State the most likely root cause and what would confirm it.
5. Follow CLAUDE.md "Fixing a bug": a failing test first (tests/test_issue_<issue>.py for Python; for
   App.tsx logic, pull the logic into a pure function and test it the same way), then the smallest fix
   of the root cause. No try/catch silencing.
6. Run `bash tests/run_all.sh`, `cd ios-app && npx tsc --noEmit`, `bash tools/check_secrets.sh`.
   All must pass. Never edit or delete an existing test.
7. Commit on a new branch `ai-fix/<issue>` authored as the owner (StudDrummer) with no AI co-author or
   session lines, push only that branch.
8. `python3 tools/triage/issues.py mark <issue> drafted --note ai-fix/<issue>`
9. Report: the issue, people affected, root cause, the test, the diff summary, test output, and what
   could not be verified (anything needing a real phone, camera or box).
If the cause cannot be found with confidence, write up the evidence and the next step instead of a fix.

## After a fix ships
Mark it fixed with the build it shipped in (`mark <issue> fixed --build "1.0 (19)"`). If the same
root cause happens again, the issue reopens itself and the owner gets a "CAME BACK" email.

## Other agents in .claude/agents/
- `debugger`: the same bug-fix procedure for a bug the owner describes.
- `reviewer`: a fresh reviewer for a diff or branch (bugs, security, the iOS rules, the public-repo rule).
