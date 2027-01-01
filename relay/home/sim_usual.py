#!/usr/bin/env python3
"""
SIM_USUAL_V1: SIMULATED people over two months: how often is an ordinary day called different, and how soon is a real change seen?
    python3 sim_usual.py
Days drift and differ from person to person; weekends differ; some days have holes. How much is an assumption, in PERSON below.
The daily numbers are compared by usual.py itself. "Old way" is the rule of jetson-backend/person_baseline.py: 1.5 spreads, with
the day itself counted in its own usual.
"""
import json
import multiprocessing
import random
import statistics
import sys

import usual as U
# usual value, day-to-day spread, spread between people
PERSON = {"pace": (0.85, 0.05, 0.15), "active_min": (150, 30, 40), "walks": (40, 8, 10), "bed_h": (8.0, 0.7, 0.8),
          "night_bed_exits": (1.6, 0.9, 0.5), "toilet_visits": (6.5, 1.5, 1.2), "breaths": (15, 0.9, 2)}
WHERE = {"pace": ["living camera", "bedroom radar"], "active_min": ["living camera", "bedroom radar"], "walks": ["bedroom radar"],
         "bed_h": ["bedroom radar"], "night_bed_exits": ["bedroom radar"], "toilet_visits": ["bath radar"], "breaths": ["bedroom radar"]}
COUNTS = ("walks", "night_bed_exits", "toilet_visits")
BIAS = {"living camera": 1.10, "bedroom radar": 0.95, "bath radar": 1.0}       # the same walk, read by different sensors


def month(rnd, n, change=None, at=None, other=None, wrong=0.0, swap_at=None):
    """n days of one person. change: (number, how much) from day `at`. wrong: share of their data that is really `other`'s."""
    me = {k: rnd.gauss(m, between) for k, (m, _, between) in PERSON.items()}
    drift, days = {k: 0.0 for k in PERSON}, []
    for d in range(n):
        src = {s: {"covered": 1.0 if rnd.random() > 0.05 else rnd.uniform(0.2, 0.9), "named": 1 - wrong} for s in BIAS}
        for k, (_, spread, _) in PERSON.items():
            drift[k] = 0.5 * drift[k] + rnd.gauss(0, spread * 0.8)
            v = me[k] + drift[k] + (0.5 * spread if d % 7 in (5, 6) else 0)
            if change and change[0] == k and d >= at:
                v += change[1]
            if other and wrong:
                v = (1 - wrong) * v + wrong * other[k]
            for s in WHERE[k]:
                part = max(0.0, v) * (BIAS[s] if k == "pace" else 1.0 / len(WHERE[k]))
                if swap_at is not None and d >= swap_at and s == "living camera" and k == "pace":
                    part *= 0.85                       # the camera was replaced by one that reads lower
                    s = "living camera 2"
                    src.setdefault(s, {"covered": 1.0, "named": 1.0})
                x = part + rnd.gauss(0, 0.01 if k == "pace" else 0)
                src[s][k] = float(round(x)) if k in COUNTS else round(x, 3)
        if swap_at is not None and d >= swap_at:
            src.pop("living camera")
        days.append({"sources": src})
    return days


def old_way(days, key):
    v = [sum(p[key] for p in d["sources"].values() if p.get(key) is not None) for d in days[-30:]]
    sd = statistics.stdev(v)
    return sd > 0 and abs(v[-1] - statistics.fmean(v)) / sd >= 1.5


def notices(days, first, last, state_of):
    """A family hears once about a change, not every day it lasts: a new notice only after three quiet days."""
    heard, n = {}, 0
    for d in range(first, last + 1):
        for key in state_of(days[:d]):
            n += d - heard.get(key, -9) > 3
            heard[key] = d
    return n


def quiet(job):
    """Days 15 to 60 of somebody nothing happens to. swap: on day 40 the camera is replaced."""
    seed, swap = job
    days = month(random.Random(seed), 60, swap_at=40 if swap else None)

    def says(state, only=None):
        return lambda past: [g["key"] for g in U.compare(past) if g["state"] == state and (only is None or g["key"] == only)]
    return {"unusual": notices(days, 15, 60, says("unusual")), "change": notices(days, 15, 60, says("change")),
            "old": notices(days, 15, 60, lambda past: [k for k in PERSON if old_way(past, k)]),
            "pace_after": notices(days, 41, 60, says("unusual", "pace")) + notices(days, 41, 60, says("change", "pace"))}


def find(job):
    """A lasting change from day 30 on: the first day it is noticed, within two weeks."""
    seed, key, much = job
    days = month(random.Random(seed), 44, (key, much), 30)
    for d in range(31, 45):
        if {x["key"]: x["state"] for x in U.compare(days[:d])}.get(key) in ("change", "unusual"):
            return d - 30
    return None


CHANGES = [("pace", -0.05), ("pace", -0.10), ("pace", -0.15), ("toilet_visits", 2), ("toilet_visits", 4), ("night_bed_exits", 2),
           ("night_bed_exits", 3), ("bed_h", -1.5), ("bed_h", 2), ("active_min", -60), ("active_min", -90), ("breaths", 2), ("breaths", 4)]


def main():
    people, tries = 100, 100
    with multiprocessing.Pool() as pool:
        plain = pool.map(quiet, [(s, False) for s in range(1000, 1000 + people)], chunksize=5)
        swapped = pool.map(quiet, [(s, True) for s in range(1000, 1000 + people)], chunksize=5)
        f = pool.map(find, [(s, k, m) for k, m in CHANGES for s in range(1000, 1000 + tries)], chunksize=10)
    months = people * 46 / 30
    per = {k: round(sum(x[k] for x in plain) / months, 2) for k in ("unusual", "change", "old")}
    print("SIMULATED. %d people nothing happens to, 46 days each, 7 numbers a day." % people)
    print("Notices a month about nothing:   one unusual day %.1f,   different for a week %.1f,   the camera's present rule %.1f" % (
        per["unusual"], per["change"], per["old"]))
    swap = [sum(x["pace_after"] > 0 for x in q) / people for q in (plain, swapped)]
    print("Pace notices in 20 days: %d%% of homes with the same camera, %d%% of homes whose camera was replaced by one that reads 15%% lower" % (
        100 * swap[0], 100 * swap[1]))
    rows = []
    for i, (k, m) in enumerate(CHANGES):
        got = [d for d in f[i * tries:(i + 1) * tries] if d]
        rows.append({"number": k, "change": m, "week": round(sum(d <= 7 for d in got) / tries, 2), "two_weeks": round(len(got) / tries, 2)})
        print("%-34s %+6g   noticed within a week: %3d%%   within two: %3d%%" % (U.NUMBERS[k][0], m, 100 * rows[-1]["week"], 100 * rows[-1]["two_weeks"]))
    if len(sys.argv) > 2 and sys.argv[1] == "--out":
        with open(sys.argv[2], "w") as out:
            json.dump({"notices_a_month": per, "pace_notices_same_camera": swap[0], "pace_notices_new_camera": swap[1], "changes": rows}, out, indent=1)


if __name__ == "__main__":
    main()
