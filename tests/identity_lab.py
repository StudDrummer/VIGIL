#!/usr/bin/env python3
"""IDENTITY_LAB_V1: measures how well VIGIL names people, on the Jetson.

    python3 ~/VIGIL/tests/identity_lab.py

You type who is in your home (as named in the app). Then, one person at a
time (and pairs if you want), each does a short routine in front of the camera:
face it, walk around, turn away, sit, leave. Twice a second the lab reads who
VIGIL says is in view (the same list the app shows) and compares it with who
is really there. At the end it prints, per person:

  right   their name was shown          wrong   someone else's name was shown
  unsure  "Identifying..." or no name   first   seconds until their name first appeared

and packs the results and the camera log into ~/vigil_identity_lab.tar.gz.

    python3 ~/VIGIL/tests/identity_lab.py --doors      (DOOR_WALKS_V1) 20 walks out through a door, two people taking
                                                       turns: is the name right at the moment they leave the picture?
Stop with Ctrl-C at any time; the same command carries on. Results go into ~/vigil_door_walks.tar.gz.
"""
import json
import os
import random
import sqlite3
import sys
import tarfile
import time

BASE = os.environ.get("VIGIL_JETSON_DIR", os.path.expanduser("~/passive-health-moniter"))
IN_VIEW = "/dev/shm/vigil_in_view.json"
ROUTINE = [("Walk in and stand facing the camera", 12), ("Walk around the room", 20),
           ("Turn your back to the camera", 10), ("Sit down in a chair", 12), ("Stand up and walk out of view", 8)]


def names():
    c = sqlite3.connect(os.path.join(BASE, "vigil.db"))
    m = {r[0]: r[1] for r in c.execute("SELECT id, name FROM persons WHERE name IS NOT NULL AND TRIM(name) != ''")}
    c.close()
    return m


def sample(idmap):
    try:
        d = json.load(open(IN_VIEW))
        if time.time() - float(d.get("t", 0)) > 3:
            return None
    except Exception:
        return None
    ids = d.get("ids") or []
    labels = d.get("labels") or []
    shown = [idmap.get(p, "?") for p in ids if p]
    unsure = sum(1 for i, p in enumerate(ids) if not p and not (i < len(labels) and labels[i] == "__dup__"))
    return shown, unsure


def ask_who(idmap):
    """NAME_CHECK_V1: a name typed differently than in the app scored that whole trial as wrong."""
    known = {n.strip().lower(): n for n in idmap.values()}
    while True:
        typed = [w.strip() for w in input("Who will take part (names as in the app, comma separated)? ").split(",") if w.strip()]
        bad = [w for w in typed if w.lower() not in known]
        if typed and not bad:
            return [known[w.lower()] for w in typed]
        print("  VIGIL does not know %s. The names are: %s" % (", ".join(bad) or "nobody", ", ".join(sorted(set(known.values()))) or "none yet"))


def run_trial(people_here, idmap):
    log = []
    t0 = time.time()
    for step, secs in ROUTINE:
        print("    %s (%d s)" % (step, secs))
        end = time.time() + secs
        while time.time() < end:
            s = sample(idmap)
            if s is not None:
                log.append((round(time.time() - t0, 1), step, s[0], s[1]))
            time.sleep(0.5)
    return log


def score(log, person, others):
    right = wrong = unsure = 0
    first = None
    for t, step, shown, uns in log:
        if step.startswith("Stand up and walk out"):
            continue
        if person in shown:
            right += 1
            first = t if first is None else first
        elif any(n != "?" for n in shown):     # someone else's name on them
            wrong += 1
        else:
            unsure += 1
    n = max(1, right + wrong + unsure)
    return {"right": round(right / n, 2), "wrong": round(wrong / n, 2), "unsure": round(unsure / n, 2), "first_s": first}


def preflight():
    """PREFLIGHT_V1"""
    ok = True
    try:
        m = names()
        print("  [ OK ] people VIGIL knows: %s" % (", ".join(sorted(set(m.values()))) or "none"))
        if not m:
            ok = False
            print("  [FIX ] add everyone in the app first (Settings, Camera, Monitored People), then Introduce them")
    except Exception as e:
        ok = False
        print("  [FIX ] cannot read %s/vigil.db: %s" % (BASE, e))
    s = sample(names() if ok else {})
    print("  [%s] camera is analysing frames right now" % (" OK " if s is not None else "FIX "))
    ok = ok and s is not None
    if s is not None:
        print("  [ OK ] in view now: %s, unsure: %d" % (", ".join(s[0]) or "nobody named", s[1]))
    print("\nReady for the recognition lab." if ok else "\nFix the items marked FIX first.")
    return ok


# DOOR_WALKS_V1: a radar in the next room can only keep the name the camera had when somebody went through the door, so that
# moment is scored by itself. Fixed on 2027-01-01, before any walk: 20 walks, right on at least 14 and wrong on at most 1.
WALKS, WALKS_RIGHT, WALKS_WRONG = 20, 14, 1
WALK_S, GONE_S = 60, 3      # longest walk; out of the picture for this long means they left


def walk_order(who):
    """Who walks when: everybody equally often, mixed, and the same after a pause."""
    order = [who[i % len(who)] for i in range(WALKS)]
    random.Random(20).shuffle(order)
    return order


def door_result(log, person):
    """log: [(seconds, names shown, people without a name)]. The last moment somebody was in the picture decides."""
    seen = [x for x in log if x[1] or x[2]]
    if not seen:
        return "not seen"
    _t, shown, unsure = seen[-1]
    if any(n not in (person, "?") for n in shown):
        return "wrong"
    return "right" if person in shown and not unsure else "unsure"


def door_walk(idmap):
    log, t0, last = [], time.time(), None
    while time.time() - t0 < WALK_S and (last is None or time.time() - last < GONE_S):
        s = sample(idmap)
        if s is not None:
            log.append((round(time.time() - t0, 1), s[0], s[1]))
            if s[0] or s[1]:
                last = time.time()
        time.sleep(0.25)
    return log, last is not None and time.time() - last >= GONE_S


def doors():
    print(__doc__)
    idmap = names()
    print("People VIGIL knows: %s" % (", ".join(sorted(set(idmap.values()))) or "nobody yet"))
    js, out = os.path.join(BASE, "door_walks.json"), os.path.expanduser("~/vigil_door_walks.tar.gz")
    res = {"people": [], "walks": []}
    if os.path.exists(js):
        old = json.load(open(js))
        if len(old["walks"]) < WALKS and input("Continue from walk %d? (Y/n) " % (len(old["walks"]) + 1)).lower() != "n":
            res = old
        else:                                                   # an older run is never replaced
            os.replace(js, "%s_%s.json" % (js[:-5], time.strftime("%m%d_%H%M%S")))
    while not res["people"]:
        who = list(dict.fromkeys(ask_who(idmap)))
        if len(who) >= 2:
            res["people"] = who
        else:
            print("  This needs two people, so that a wrong name is possible.")
    print("\nThe person who walks starts OUT of the camera's view. Everybody else stays out of view the whole time.")
    try:
        for i, person in enumerate(walk_order(res["people"]), 1):
            while i > len(res["walks"]):
                input("\n[%d/%d] %s: walk in, cross the room, and leave through the door. Press Enter, then go..." % (i, WALKS, person))
                log, left = door_walk(idmap)
                if not log:
                    print("    The camera is not analysing. Run this with --check. Nothing was counted.")
                    continue
                if not left and door_result(log, person) != "not seen":
                    print("    Somebody is still in the picture after %d s, so this one does not count. Again, please." % WALK_S)
                    continue
                said = door_result(log, person)
                if input("    Done. Did only %s walk, and leave through the door? (Y/n) " % person).lower().startswith("n"):
                    res.setdefault("again", []).append({"who": person, "said": said, "log": log})
                    print("    Kept apart. Again, please.")
                else:
                    res["walks"].append({"who": person, "said": said, "log": log})
                    print("    %s" % {"right": "RIGHT", "wrong": "WRONG name", "unsure": "no name", "not seen": "never seen"}[said])
                with open(js + ".new", "w") as f:
                    json.dump(res, f, indent=1)
                os.replace(js + ".new", js)
    except KeyboardInterrupt:
        print("\nStopped. The same command carries on from here.")
    said = [w["said"] for w in res["walks"]]
    print("\n%d walks: right %d, wrong %d, no name %d, never seen %d" % (
        len(said), said.count("right"), said.count("wrong"), said.count("unsure"), said.count("not seen")))
    if len(said) == WALKS:
        good = said.count("right") >= WALKS_RIGHT and said.count("wrong") <= WALKS_WRONG
        print("%s: the mark is right on at least %d and wrong on at most %d." % ("PASSED" if good else "NOT PASSED", WALKS_RIGHT, WALKS_WRONG))
    if os.path.exists(js):
        with tarfile.open(out, "w:gz") as tz:
            tz.add(js, arcname="door_walks.json")
        print("Packed: %s  (send this file)" % out)


def main():
    if "--check" in sys.argv:
        sys.exit(0 if preflight() else 1)
    if "--doors" in sys.argv:
        return doors()
    print(__doc__)
    idmap = names()
    print("People VIGIL knows: %s" % (", ".join(sorted(set(idmap.values()))) or "nobody yet"))
    who = ask_who(idmap)
    results = {"people": who, "trials": []}
    try:
        for p in who:
            input("\n%s alone: everyone else out of view. Press Enter, then %s walks in..." % (p, p))
            log = run_trial([p], idmap)
            sc = score(log, p, [o for o in who if o != p])
            results["trials"].append({"who": [p], "score": sc, "log": log})
            print("    %s: right %d%%  wrong %d%%  unsure %d%%  first named after %s s" % (
                p, sc["right"] * 100, sc["wrong"] * 100, sc["unsure"] * 100, sc["first_s"]))
        if len(who) >= 2 and input("\nAlso test two people together? (y/N) ").lower().startswith("y"):
            a, b = who[0], who[1]
            input("%s and %s together. Press Enter, then both walk in..." % (a, b))
            log = run_trial([a, b], idmap)
            both = sum(1 for _t, _s, shown, _u in log if a in shown and b in shown)
            swap = sum(1 for _t, _s, shown, _u in log if shown.count(a) > 1 or shown.count(b) > 1)
            results["trials"].append({"who": [a, b], "both_named": round(both / max(1, len(log)), 2), "log": log})
            print("    both named correctly %d%% of the time" % (100 * both / max(1, len(log))))
    except KeyboardInterrupt:
        print("\nStopped early.")
    out = os.path.expanduser("~/vigil_identity_lab.tar.gz")
    js = os.path.join(BASE, "identity_lab_results.json")
    json.dump(results, open(js, "w"), indent=1)
    with tarfile.open(out, "w:gz") as tz:
        tz.add(js, arcname="identity_lab_results.json")
        for p in ("camera.log", "logs/camera.log"):
            if os.path.exists(os.path.join(BASE, p)):
                tz.add(os.path.join(BASE, p), arcname="camera.log")
                break
    print("\nPacked: %s  (send this file)" % out)


if __name__ == "__main__":
    main()
