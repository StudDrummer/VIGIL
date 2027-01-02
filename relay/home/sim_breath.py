#!/usr/bin/env python3
"""SIM_BREATH_V1: SIMULATED echoes, to see when breath.py is right and when it rightly says nothing.   python3 sim_breath.py"""
import cmath
import json
import math
import multiprocessing
import random
import statistics
import sys

from breath import WAVE_MM, WINDOW_S, chest, rate

HZ = 20


def echo(rnd, per_min, deep, noise, moves=0.0, second=None, heart=0.3, uneven=0.08, wall=3.0):
    """One window of complex echoes: a fixed wall, a chest whose breaths differ in length and depth, a heartbeat, slow sway, noise."""
    def breathing(r, d):
        out, t, left = [], 0.0, rnd.uniform(0, 1)
        length, size = 60 / r, d
        for _ in range(WINDOW_S * HZ):
            left += 1 / HZ / length
            if left >= 1:
                left -= 1
                length, size = 60 / r * max(0.5, rnd.gauss(1, uneven)), d * max(0.3, rnd.gauss(1, 0.15))
            rise = 0.4                                 # breathing in is quicker than out
            s = 0.5 - 0.5 * math.cos(math.pi * left / rise) if left < rise else 0.5 + 0.5 * math.cos(math.pi * (left - rise) / (1 - rise))
            out.append(size * s)
            t += 1 / HZ
        return out
    a = breathing(per_min, deep) if per_min else [0.0] * (WINDOW_S * HZ)
    b = breathing(second[0], second[1]) if second else None
    beat, sway, jump, out = rnd.uniform(55, 85), 0.0, 0.0, []
    wall_z, start = cmath.rect(wall, rnd.uniform(0, 6.28)), rnd.uniform(0, 6.28)
    when = rnd.uniform(5, WINDOW_S - 5) if rnd.random() < moves else None
    for i in range(WINDOW_S * HZ):
        t = i / HZ
        sway += rnd.gauss(0, 0.02)
        if when and when < t < when + 1.5:
            jump += rnd.gauss(0, 1) * 4 + 1.5
        mm = a[i] + sway + jump + (heart * math.sin(2 * math.pi * beat / 60 * t) if per_min else 0)
        z = wall_z + (cmath.rect(1, start + 4 * math.pi * mm / WAVE_MM) if per_min else 0)
        if b:
            z += cmath.rect(0.8, 1 + 4 * math.pi * b[i] / WAVE_MM)
        out.append(z + complex(rnd.gauss(0, noise), rnd.gauss(0, noise)))
    return out


CASES = [("lying still, chest moves 4 mm", dict(deep=4, noise=0.1)), ("shallow, 1 mm", dict(deep=1, noise=0.1)),
         ("shallow and a weak echo", dict(deep=1, noise=0.5)), ("weak echo", dict(deep=4, noise=0.5)), ("very weak echo", dict(deep=4, noise=1.0)),
         ("uneven breathing", dict(deep=4, noise=0.1, uneven=0.25)), ("turns over in half the windows", dict(deep=4, noise=0.1, moves=0.5)),
         ("two people at the same distance", dict(deep=4, noise=0.1, second=True)), ("empty bed", dict(deep=0, noise=0.1, per_min=0))]


def one(job):
    case, seed = job
    rnd, k = random.Random(seed), dict(CASES[case][1])
    true = k.pop("per_min", None)
    true = rnd.uniform(10, 24) if true is None else true
    if k.pop("second", None):
        k["second"] = (rnd.uniform(10, 24), 4)
    deep = k.pop("deep")
    got, why = rate(chest(echo(rnd, true, deep, **k)), HZ)
    near = got is not None and (abs(got - true) <= 2 or bool(k.get("second")) and abs(got - k["second"][0]) <= 2)
    return got, why, true, near


def main():
    n = 100
    with multiprocessing.Pool() as pool:
        res = pool.map(one, [(c, s) for c in range(len(CASES)) for s in range(n)], chunksize=20)
    print("SIMULATED. %d windows of %d s each. 'Right' is within 2 breaths a minute." % (n, WINDOW_S))
    rows = []
    for c, (name, _) in enumerate(CASES):
        part = res[c * n:(c + 1) * n]
        said = [r for r in part if r[0] is not None]
        whys = statistics.multimode([r[1] for r in part if r[1]]) if len(said) < n else []
        row = {"case": name, "answered": len(said) / n, "right_of_answered": round(sum(r[3] for r in said) / len(said), 3) if said else None,
               "middle_error": round(statistics.median(abs(r[0] - r[2]) for r in said), 2) if said else None, "else": whys[:1]}
        rows.append(row)
        print("%-34s answered %3d%%   right %s   middle error %s   otherwise: %s" % (
            name, 100 * row["answered"], "%3.0f%%" % (100 * row["right_of_answered"]) if said else "  - ", row["middle_error"], ", ".join(whys[:1]) or "-"))
    if len(sys.argv) > 2 and sys.argv[1] == "--out":
        with open(sys.argv[2], "w") as f:
            json.dump(rows, f, indent=1)


if __name__ == "__main__":
    main()
