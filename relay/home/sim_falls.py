#!/usr/bin/env python3
"""
SIM_FALLS_V1: SIMULATED comparison of ways to join a camera and a radar for falls.   python3 sim_falls.py
How good each sensor is alone comes from VIGIL's own few staged falls, so every answer is a range, not a number: with 8 or 16
falls nobody knows the true rate. Invented here: how often the two sensors fail on the same fall, how often people get up, and how
many ordinary moments in a week look a bit like a fall. The rules compared are the ones in falls.py, run through that very code.
"""
import argparse
import json
import random
import statistics
import sys

from falls import MAYBE, SURE, Judge

N = statistics.NormalDist()
# falls found, falls staged, ordinary moments flagged, ordinary moments
CAMERA = {"camera as in the home labs (first tries, 24 Dec)": (10, 16, 3, 15), "camera as on public clips (25 Dec)": (64, 68, 8, 81)}
RADAR = (6, 8, 0, 4)                                   # C1001, 28 Dec. Not the sensor of the ceiling product, which has no result yet
BLIND = 0.15                                           # share of falls where the camera's view is blocked
ALIKE = 0.3                                            # how much the two fail on the same falls (0 not at all, 1 always)
UP_FALL, UP_ORDINARY = 0.3, 0.9                        # upright again within a minute
WEEKLY = 20                                            # ordinary moments a week that look a bit like a fall, per room
WIDER = 0.6                                            # how much lower the bar for "maybe" is


def beta(rnd, yes, n):
    return min(0.999, max(0.001, rnd.betavariate(yes + 1, n - yes + 1)))


def said(score, bar):
    return SURE if score > bar else MAYBE if score > bar - WIDER else None


def graded(camera, radar, up, sees_up):
    """Plays one event through falls.py: reports 2 s apart, then a minute of being up or not. Returns (alerted, taken back)."""
    j, out = Judge(), []
    for t, sensor, strength in ((0, "camera", camera), (2, "radar", radar)):
        if strength:
            out += j.report(t, "room", sensor, strength, "a")
    for t in range(3, 70):
        if up and sees_up and t > 20:
            j.upright(t, "room", "a")
        out += j.tick(t)
    return any(o["do"] == "alert" for o in out), any(o["do"] == "got_up" for o in out)


def study(cam, rad=RADAR, blind=BLIND, alike=ALIKE, worlds=150, events=250, seed=1):
    rnd = random.Random(seed)
    names = ("camera alone", "radar alone", "both must agree", "either one is enough", "falls.py, both", "falls.py, radar only")
    found, lying, false, stays = ({n: [] for n in names} for _ in range(4))
    memo = {}

    def g(c, r, up, sees):
        key = (c, r, up, sees)
        if key not in memo:
            memo[key] = graded(*key)
        return memo[key]
    for _ in range(worlds):
        ch, cf, rh, rf = beta(rnd, *cam[:2]), beta(rnd, *cam[2:]), beta(rnd, *rad[:2]), beta(rnd, *rad[2:])
        cbar, rbar = -N.inv_cdf(cf), -N.inv_cdf(rf)    # the bar that gives this false share; then how far above it falls sit
        cmid, rmid = cbar + N.inv_cdf(ch), rbar + N.inv_cdf(rh)
        for fall, store in ((True, found), (False, false)):
            n = {k: 0 for k in names}
            low = {k: 0 for k in names}
            back = {k: 0 for k in names}
            downs = 0
            for _ in range(events):
                both = rnd.gauss(0, 1)
                c, r = ((alike ** 0.5) * both + ((1 - alike) ** 0.5) * rnd.gauss(0, 1) + m * fall for m in (cmid, rmid))
                see = rnd.random() > blind
                c = said(c, cbar) if see else None
                r = said(r, rbar)
                up = rnd.random() < (UP_FALL if fall else UP_ORDINARY)
                got = {"camera alone": c == SURE, "radar alone": r == SURE, "both must agree": c == SURE and r == SURE,
                       "either one is enough": SURE in (c, r), "falls.py, both": g(c, r, up, True)[0], "falls.py, radar only": g(None, r, up, True)[0]}
                back["falls.py, both"] += g(c, r, up, True)[1]
                back["falls.py, radar only"] += g(None, r, up, True)[1]
                downs += not up
                for k, yes in got.items():
                    n[k] += yes
                    low[k] += yes and not up
            for k in names:
                store[k].append(n[k] / events * (1 if fall else WEEKLY))
                if fall:
                    lying[k].append(low[k] / max(1, downs))
                else:
                    stays[k].append((n[k] - back[k]) / events * WEEKLY)
    return {k: {"found": spread(found[k]), "found_still_down": spread(lying[k]), "false_week": spread(false[k]),
                "false_week_not_taken_back": spread(stays[k])} for k in names}


def spread(v):
    v = sorted(v)
    return [round(v[int(q * (len(v) - 1))], 3) for q in (0.05, 0.5, 0.95)]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    print("SIMULATED. Middle value, and the range that holds 90 of 100 possible truths given how few falls were staged.")
    rows = []
    for label, cam in CAMERA.items():
        for more in ({}, {"alike": 0.0}, {"alike": 0.7}, {"blind": 0.4}):
            if more and label != list(CAMERA)[0]:
                continue
            res = study(cam, **more)
            rows.append({"camera": label, "change": more, "result": res})
            print("\n%s %s\n%-24s %-20s %-23s %-22s %s" % (label, more or "", "", "falls found", "...of those still down", "false alerts a week", "...not taken back"))
            for k, r in res.items():
                print("%-24s %3.0f%% (%.0f to %.0f)       %3.0f%% (%.0f to %.0f)       %.1f (%.1f to %.1f)       %.1f" % (
                    (k,) + tuple(100 * r["found"][i] for i in (1, 0, 2)) + tuple(100 * r["found_still_down"][i] for i in (1, 0, 2))
                    + tuple(r["false_week"][i] for i in (1, 0, 2)) + (r["false_week_not_taken_back"][1],)))
    if args.out:
        with open(args.out, "w") as f:
            json.dump(rows, f, indent=1)


if __name__ == "__main__":
    sys.exit(main())
