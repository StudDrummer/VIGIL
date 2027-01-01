#!/usr/bin/env python3
"""
REAL_HOMES_V1: usual.py on REAL recorded homes of older people who live alone, instead of pretend people.
    python3 real_homes.py FOLDER [build|check]      FOLDER holds hh*.csv, tm*.csv, ihs*.csv out of labeled_data.zip from
                                                    https://zenodo.org/records/15708568 (CASAS, Washington State University, CC BY 4.0).
The recordings are not in this repository. Homes with one resident and 45 days or more are used, in two halves chosen by their order
before anything was looked at: "build" may be used to improve usual.py, "check" only to see whether it really got better.

The sensors are motion sensors, and people wrote down the activities afterwards. So this tests the comparing (usual.py), not VIGIL's
radar or camera. Nobody wrote down when somebody was ill, so a notice here is "a notice", not "a false notice".
Pace is the time over the same three sensors in a row, as a share of this person's first two weeks, times 0.85 so that the limits in
m/s in usual.py mean about the same.
"""
import collections
import datetime
import multiprocessing
import os
import statistics
import sys

import usual as U
from sim_usual import notices, old_way

ALONE = (["hh%d" % n for n in range(101, 131) if n not in (107, 121)] + ["ihs07", "ihs11"] + ["tm%03d" % n for n in range(1, 44) if n not in (4, 24, 27, 30, 33)])
DAY = datetime.timedelta(1)
MIN_HOME_DAYS = 45


def read(path):
    """[(time, sensor)] of every motion, [time] of everything, [(activity, begin, end)]"""
    motion, alive, acts, opened = [], [], [], {}
    with open(path, errors="replace") as f:
        for row in f:
            p = row.rstrip("\n").split(",")
            try:
                t = datetime.datetime.fromisoformat(p[0] + "T" + (p[1] + "00000")[:15] if "." in p[1] else p[0] + "T" + p[1])
            except (ValueError, IndexError):
                continue
            alive.append(t)
            if len(p) > 3 and p[3] == "ON" and "Door" not in p[2]:
                motion.append((t, p[2]))
            if len(p) > 4 and p[4].endswith('="begin"'):
                opened[p[4][:-8]] = t
            elif len(p) > 4 and p[4].endswith('="end"') and p[4][:-6] in opened:
                acts.append((p[4][:-6], opened.pop(p[4][:-6]), t))
    return sorted(motion), sorted(alive), acts


def spread_over_days(pieces):
    """Hours of each day inside [(from, to)]."""
    out = collections.Counter()
    for a, z in pieces:
        while a < z:
            end = min(z, datetime.datetime.combine(a.date() + DAY, datetime.time()))
            out[a.date()] += (end - a).total_seconds() / 3600
            a = end
    return out


def days_of(path):
    motion, alive, acts = read(path)
    first, last = alive[0].date() + DAY, alive[-1].date() - DAY
    dates = [first + i * DAY for i in range((last - first).days + 1)]
    off = spread_over_days([(a, b) for a, b in zip(alive, alive[1:]) if (b - a).total_seconds() > 24 * 3600])      # recorder off
    asleep = [(a, z) for n, a, z in acts if n == "Sleep"]
    still = [(a[0], b[0]) for a, b in zip(motion, motion[1:]) if (b[0] - a[0]).total_seconds() > 2 * 3600]
    away = spread_over_days([(a, b) for a, b in still if not any(s < b and z > a for s, z in asleep)])
    minutes = collections.defaultdict(set)
    for t, _ in motion:
        minutes[t.date()].add((t.hour, t.minute))
    walks = collections.defaultdict(list)                      # (three sensors in a row) -> [(day, seconds)]
    for a, b, c in zip(motion, motion[1:], motion[2:]):
        s = (c[0] - a[0]).total_seconds()
        if 1.5 <= s <= 12 and len({a[1], b[1], c[1]}) == 3:
            walks[(a[1], b[1], c[1])].append((a[0].date(), s))
    early, ratio = set(dates[:14]), collections.defaultdict(list)
    for w in sorted(walks, key=lambda w: -sum(d in early for d, _ in walks[w]))[:8]:
        known = [s for d, s in walks[w] if d in early]
        for d, s in walks[w] if known else []:
            ratio[d].append(statistics.median(known) / s)
    out = []
    for d in dates:
        noon = datetime.datetime.combine(d, datetime.time(12))
        night = [(max(a, noon - DAY), min(z, noon)) for a, z in asleep if z > noon - DAY and a < noon]
        part = {"covered": 1 - min(24, off[d]) / 24, "present_h": 24 - min(24, off[d] + away[d]), "active_min": len(minutes[d]), "pace": None,
                "bed_h": None, "night_bed_exits": None, "toilet_visits": sum(n in ("Toilet", "Bed_Toilet_Transition") and a.date() == d for n, a, _ in acts)}
        if len(ratio[d]) >= 10:
            part["pace"] = 0.85 * statistics.median(ratio[d])
        if night:
            part["bed_h"] = sum((z - a).total_seconds() for a, z in night) / 3600
            part["night_bed_exits"] = len(night) - 1
        out.append({"date": str(d), "sources": {"home": part}})
    return out


def says(state, only=None):
    return lambda past: [g["key"] for g in U.compare(past) if g["state"] == state and only in (None, g["key"])]


def present_rule(past):
    """person_baseline.py's rule, only for days that have the number."""
    out = []
    for k in KEYS:
        seen = [d for d in past if d["sources"]["home"].get(k) is not None]
        if seen and seen[-1] is past[-1] and len(seen) >= 7 and old_way(seen, k):
            out.append(k)
    return out


def put_in(days, at, key, much):
    """The same real days, with a change added from day `at` on."""
    out = []
    for i, d in enumerate(days[:at + 14]):
        part = dict(d["sources"]["home"])
        if i >= at and part.get(key) is not None:
            part[key] = max(0, part[key] + much)
        out.append({"sources": {"home": part}})
    return out


def found(days, at, key, much):
    days = put_in(days, at, key, much)
    return any({g["key"]: g["state"] for g in U.compare(days[:d])}.get(key) in ("change", "unusual") for d in range(at + 1, at + 15))


KEYS = ("pace", "active_min", "bed_h", "night_bed_exits", "toilet_visits")
CHANGES = [("pace", -0.10), ("pace", -0.15), ("toilet_visits", 2), ("toilet_visits", 4), ("night_bed_exits", 2), ("night_bed_exits", 3),
           ("bed_h", -1.5), ("bed_h", 2), ("active_min", -60), ("active_min", -90)]


def home(path):
    days = days_of(path)
    if len(days) < MIN_HOME_DAYS:
        return None
    n, res = len(days), {"home": os.path.basename(path)[:-4], "days": len(days)}
    res["usual"] = {}
    for k in KEYS:
        v = [d["sources"]["home"][k] for d in days if d["sources"]["home"][k] is not None and d["sources"]["home"]["covered"] >= 0.8]
        if len(v) > 10:
            mid = statistics.median(v)
            res["usual"][k] = (round(mid, 2), round(1.4826 * statistics.median(abs(x - mid) for x in v), 2))
    res["unusual"], res["change"] = (notices(days, 15, n, says(s)) for s in ("unusual", "change"))
    res["by"] = {k: notices(days, 15, n, says("unusual", k)) + notices(days, 15, n, says("change", k)) for k in KEYS}
    res["old"] = notices(days, 15, n, present_rule)
    starts = range(21, n - 14, max(1, (n - 35) // 12))
    res["found"] = {(k, m): [found(days, at, k, m) for at in starts] for k, much in CHANGES for m in (much, 0)}
    return res


def main():
    paths = [p for p in (os.path.join(sys.argv[1], h + ".csv") for h in ALONE) if os.path.exists(p)]
    with multiprocessing.Pool() as pool:
        homes = [h for h in pool.imap(home, paths, chunksize=1) if h]
    half = sys.argv[2] if len(sys.argv) > 2 else "build"
    homes = homes[0 if half == "build" else 1::2]
    months = sum(h["days"] - 14 for h in homes) / 30
    print("REAL HOMES (%s half): %d older people living alone, %d days" % (half, len(homes), sum(h["days"] for h in homes)))
    for h in homes:
        m = (h["days"] - 14) / 30
        print("  %-6s %4d days  notices a month %.1f (present rule %.1f)   %s" % (h["home"], h["days"], (h["unusual"] + h["change"]) / m, h["old"] / m,
              "  ".join("%s %g+-%g: %d" % (k, *h["usual"].get(k, (0, 0)), h["by"][k]) for k in KEYS)))
    print("Notices a month:  one unusual day %.1f,  different for a week %.1f,  the camera's present rule %.1f" % tuple(
        sum(h[k] for h in homes) / months for k in ("unusual", "change", "old")))
    for k, much in CHANGES:
        with_it, without = ([x for h in homes for x in h["found"][(k, m)]] for m in (much, 0))
        print("  %-28s %+5g   noticed within two weeks %3d%%   (the same weeks without the change: %d%%)" % (
            U.NUMBERS[k][0], much, 100 * sum(with_it) / len(with_it), 100 * sum(without) / len(without)))


if __name__ == "__main__":
    main()
