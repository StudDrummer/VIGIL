#!/usr/bin/env python3
"""SIM_LINE_UP_V1: SIMULATED. How long must one person walk about before a camera and a radar agree on the floor?   python3 sim_line_up.py"""
import json
import math
import multiprocessing
import random
import statistics
import sys

from line_up import line_up, where

ROOM = (4.6, 3.8)


def camera(x, y, at=(0.1, 0.1, 2.1), aim=(2.6, 2.2, 0.6), wide=1.0):
    """A pinhole camera high in a corner. Returns the spot in the picture as shares of its width and height, or None."""
    f = [aim[i] - at[i] for i in range(3)]
    n = math.sqrt(sum(v * v for v in f))
    f = [v / n for v in f]
    side = math.hypot(f[0], f[1])
    right = (f[1] / side, -f[0] / side, 0.0)
    up = (-f[2] * f[0] / side, -f[2] * f[1] / side, side)
    d = (x - at[0], y - at[1], -at[2])
    depth = sum(a * b for a, b in zip(d, f))
    if depth < 0.2:
        return None
    u = 0.5 + wide * 0.5 * sum(a * b for a, b in zip(d, right)) / depth
    v = 0.5 - wide * 0.9 * sum(a * b for a, b in zip(d, up)) / depth
    return (u, v) if 0 <= u <= 1 and 0 <= v <= 1 else None


def walk(rnd, minutes, narrow=False):
    t, x, y, out = 0.0, 2.0, 2.0, []
    while t < minutes * 60:
        gx, gy = (rnd.uniform(0.4, ROOM[0] - 0.4), 2.0 if narrow else rnd.uniform(0.4, ROOM[1] - 0.4))
        pace, rest = rnd.uniform(0.4, 1.0), rnd.expovariate(1 / 8)
        steps = max(1, int(math.dist((x, y), (gx, gy)) / pace * 10))
        for i in range(steps):
            out.append((t, x + (gx - x) * i / steps, y + (gy - y) * i / steps))
            t += 0.1
        x, y = gx, gy
        for _ in range(int(rest * 10)):
            out.append((t, x, y))
            t += 0.1
    return out


def one(job):
    seed, minutes, noise, delay, wrong, narrow = job
    rnd = random.Random(seed)
    path = walk(rnd, minutes, narrow)
    lean = [rnd.uniform(-0.15, 0.15) for _ in range(4)]           # the radar's own error is not only jitter: it bends the room a little
    radar, cam = [], []
    for i, (t, x, y) in enumerate(path):
        slow = 0.5 * noise
        radar.append((t, x + lean[0] + lean[1] * (y - 2) + rnd.gauss(0, slow) + slow * math.sin(t / 7), y + lean[2] + lean[3] * (x - 2) + rnd.gauss(0, slow)))
        if i % 2 == 0:
            spot = camera(x, y)
            if spot:
                u, v = (spot[0] + rnd.gauss(0, 0.01), spot[1] + rnd.gauss(0, 0.015))
                if rnd.random() < wrong:               # feet behind furniture: the box ends higher up in the picture
                    v -= rnd.uniform(0.05, 0.3)
                cam.append((t + delay, u, v))
    got, why = line_up(cam, radar, seed)
    if not got:
        return None, why
    misses, seen = [], 0
    for _ in range(200):
        x, y = rnd.uniform(0.4, ROOM[0] - 0.4), rnd.uniform(0.4, ROOM[1] - 0.4)
        spot = camera(x, y)
        if spot:
            p, seen = where(got, *spot), seen + 1
            radar_says = (x + lean[0] + lean[1] * (y - 2), y + lean[2] + lean[3] * (x - 2))
            if p:
                misses.append(math.dist(p, radar_says))
    return statistics.median(misses), got["delay"], sorted(misses)[int(0.95 * len(misses))], len(misses) / seen


def main():
    cases = [("2 minutes", 2, 0.4, 1.5, 0.15, False), ("5 minutes", 5, 0.4, 1.5, 0.15, False), ("15 minutes", 15, 0.4, 1.5, 0.15, False),
             ("5 min, radar twice as rough", 5, 0.8, 1.5, 0.15, False), ("5 min, feet hidden 40%", 5, 0.4, 1.5, 0.4, False),
             ("5 min, only along one line", 5, 0.4, 1.5, 0.15, True)]
    n, rows = 12, []
    with multiprocessing.Pool() as pool:
        res = pool.map(one, [(s,) + c[1:] for c in cases for s in range(n)])
    print("SIMULATED. Camera in a corner, radar error about as the maker states, camera 1.5 s late. 12 pretend rooms each.")
    for i, c in enumerate(cases):
        part = res[i * n:(i + 1) * n]
        ok = [r for r in part if r[0] is not None]
        rows.append({"case": c[0], "ready": len(ok), "of": n, "error": round(statistics.median(r[0] for r in ok), 2) if ok else None,
                     "worst": round(max(r[2] for r in ok), 2) if ok else None,
                     "covered": round(statistics.median(r[3] for r in ok), 2) if ok else None, "delays": sorted({r[1] for r in ok})})
        print("%-30s ready in %2d of %d rooms   middle error %s m, 95 of 100 spots in the worst room within %s m, %s of the view usable   delay found %s%s" % (
            c[0], len(ok), n, rows[-1]["error"], rows[-1]["worst"], rows[-1]["covered"], rows[-1]["delays"],
            "" if len(ok) == n else "   otherwise: " + "; ".join(sorted({r[1] for r in part if r[0] is None}))))
    if len(sys.argv) > 2 and sys.argv[1] == "--out":
        with open(sys.argv[2], "w") as f:
            json.dump(rows, f, indent=1)


if __name__ == "__main__":
    main()
