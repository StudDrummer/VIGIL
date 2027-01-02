#!/usr/bin/env python3
"""
SIM_HOME_V1: a whole SIMULATED home, down to the radar's dots and the camera's spots, run through brain.py as it will run on the box.
    python3 sim_home.py                 three packages, a few hours each
The other studies look at one part at a time; this one shows that the parts fit together and with either sensor missing.
"""
import json
import math
import multiprocessing
import random
import sys

import brain as B
from sim_line_up import camera as in_picture

LIVING = {"name": "living", "size": [4.6, 3.8], "radar": [2.3, 1.9], "down": "z", "zones": [
    {"name": "Street door", "kind": "door", "box": [3.9, 0, 4.6, 0.7], "to": "outside"},
    {"name": "Hall door", "kind": "door", "box": [3.9, 3.0, 4.6, 3.8], "to": "hall"}, {"name": "Sofa", "kind": "chair", "box": [0.3, 2.9, 2.0, 3.8]}]}
BEDROOM = {"name": "bedroom", "size": [4.0, 3.4], "radar": [2.0, 1.7], "down": "z", "zones": [
    {"name": "Door", "kind": "door", "box": [0, 2.6, 0.8, 3.4], "to": "hall"}, {"name": "Bed", "kind": "bed", "box": [1.6, 0, 4.0, 1.9]}]}
BATH = {"name": "bath", "size": [2.6, 2.2], "radar": [1.3, 1.1], "down": "z", "zones": [
    {"name": "Door", "kind": "door", "box": [0, 0, 0.8, 0.8], "to": "hall"}, {"name": "Toilet", "kind": "toilet", "box": [1.8, 1.4, 2.6, 2.2]}]}
MAPS = {"living": LIVING, "bedroom": BEDROOM, "bath": BATH}
DOOR = {("living", "outside"): (4.25, 0.35), ("living", "hall"): (4.25, 3.4), ("bedroom", "hall"): (0.4, 3.0), ("bath", "hall"): (0.4, 0.4)}
SPOTS = {"living": [(1.2, 3.3, 0.75), (2.5, 1.0, 1.1), (1.0, 1.0, 1.1), (3.2, 2.4, 1.1)], "bedroom": [(2.4, 1.0, 0.6), (3.2, 1.0, 0.6), (1.2, 2.4, 1.1)],
         "bath": [(2.2, 1.8, 0.75), (1.0, 1.7, 1.1)]}
CAM_DOORS = {}
for to in ("outside", "hall"):
    x, y = DOOR[("living", to)]
    u, v = in_picture(x, y)
    CAM_DOORS[to] = [u - 0.12, v - 0.15, u + 0.12, v + 0.15]
PACKAGES = {"radar": {"living": ["radar"], "bedroom": ["radar"], "bath": ["radar"]}, "camera": {"living": ["camera"]},
            "both": {"living": ["camera", "radar"], "bedroom": ["radar"], "bath": ["radar"]}}


def conf(package, people):
    rooms = dict({"living": [], "bedroom": [], "bath": [], "hall": []}, **PACKAGES[package])
    return {"people": people, "rooms": rooms, "doors": [["outside", "living"], ["living", "hall"], ["hall", "bedroom"], ["hall", "bath"]],
            "details": {r: {"radar_room": MAPS[r], "camera_doors": CAM_DOORS if r == "living" else {}} for r in MAPS if rooms[r]}}


class Walker:
    """A pretend person: walks from place to place through the doors, sits, lies down, and falls when told to."""
    def __init__(self, rnd, name, start, pace, fall_at=None):
        self.rnd, self.name, self.pace, self.fall_at = rnd, name, pace, fall_at
        self.room, (self.x, self.y, self.h) = start, SPOTS[start][rnd.randrange(2)]
        self.goal, self.soon = "", rnd.choice([0.0, rnd.uniform(3, 40)])       # falls in the doorway, or somewhat later
        self.plan, self.wait, self.fell, self.moved = [], rnd.uniform(5, 60), None, 0.0

    def choose(self, others):
        def free(room, spot):                          # two people do not sit on each other, and the bathroom is for one
            return not any(w.room == room and room == "bath" or w.goal == room + str(spot[:2]) for w in others if w is not self)
        to = self.rnd.choices(["living", "bedroom", "bath"], [4, 2, 2])[0]
        spots = [s for s in SPOTS[to] if free(to, s)]
        if not spots:
            self.wait = 20
            return
        path = []
        if to != self.room:
            path += [(self.room,) + DOOR[(self.room, "hall")] + (1.1,), ("hall", self.rnd.uniform(2, 6))]
            path += [(to,) + DOOR[(to, "hall")] + (1.1,)]
        spot = self.rnd.choice(spots)
        self.goal = to + str(spot[:2])
        path += [(to, spot[0] + self.rnd.uniform(-0.15, 0.15), spot[1] + self.rnd.uniform(-0.15, 0.15), 1.1), ("sit", spot[2])]
        self.plan, self.wait = path, self.rnd.uniform(30, 400)

    def step(self, t, dt, others=()):
        if self.fell is not None:
            return
        self.soon -= dt if self.fall_at and t >= self.fall_at and self.room == "bath" else 0
        if self.soon < 0:
            self.h, self.fell, self.moved = 0.2, t, t
            return
        if self.plan:
            goal = self.plan[0]
            if goal[0] == "hall":
                self.room = "hall"
                self.plan[0] = ("hall", goal[1] - dt)
                if goal[1] <= dt:
                    self.plan.pop(0)
                    self.room, self.x, self.y = self.plan[0][:3]
                self.moved = t
                return
            if goal[0] == "sit":
                self.h = goal[1]
                self.plan.pop(0)
                return
            d, step = math.dist((self.x, self.y), goal[1:3]), self.pace * dt
            self.h = 1.1
            self.moved = t
            if d <= step:
                self.x, self.y = goal[1:3]
                self.plan.pop(0)
            else:
                self.x, self.y = self.x + (goal[1] - self.x) * step / d, self.y + (goal[2] - self.y) * step / d
        else:
            self.wait -= dt
            if self.rnd.random() < dt / 20:            # fidgets
                self.moved = t
            if self.wait <= 0:
                self.choose(others)


def play(package, people, hours, seed, fall=False, look_wrong=0.05, t0=1798000000.0, late=0.4, rough=1.0):
    """Returns (share of time right/wrong/someone, per room), the decisions, and the brain."""
    rnd, jitter = random.Random(seed), 0.12 * rough                # rough=2: twice the jitter, half the time until a still person fades
    b = B.Brain(conf(package, people), beside=False)
    b.keep_settled = []
    walkers = [Walker(rnd, p, rnd.choice(list(SPOTS)), rnd.uniform(0.6, 1.0), t0 + hours * 3600 - 3000 if fall and i == 0 else None) for i, p in enumerate(people)]
    tracks, truth, out, no = {}, {}, [], 0
    for i in range(int(hours * 36000)):
        t = t0 + i / 10
        for w in walkers:
            w.step(t, 0.1, walkers)
        for room, sensors in b.home.rooms.items():
            here = [w for w in walkers if w.room == room]
            if "radar" in sensors:
                m = MAPS[room]
                dots = [(k, w.x + rnd.gauss(0, jitter), w.y + rnd.gauss(0, jitter), w.h + rnd.gauss(0, jitter)) for k, w in enumerate(here)
                        if t - w.moved < 25 / rough]
                if rnd.random() < 0.002 * rough ** 2:
                    dots.append((9, rnd.uniform(0, m["size"][0]), rnd.uniform(0, m["size"][1]), 1.0))
                b.radar(room, t, dots)
                for x in b.rooms[room].bodies:         # the truth, for marking: who is really nearest to what it follows
                    if x.xy and here and i % 10 == 0:
                        near = min(here, key=lambda w: math.dist((w.x, w.y), x.xy))
                        if math.dist((near.x, near.y), x.xy) < 1:
                            truth.setdefault(x.id, []).append((t, near.name))
            if "camera" in sensors and i % 5 == 0:
                seen = []
                for w in here:
                    spot = in_picture(w.x, w.y)
                    if not spot or rnd.random() < 0.05:
                        continue
                    k = tracks.get(w.name)
                    if k is None or t - k["last"] > 2 or rnd.random() < 0.0005:
                        no += 1
                        wrong = rnd.random() < look_wrong and len(people) > 1
                        k = tracks[w.name] = {"id": no, "from": t, "says": None if rnd.random() < 0.25 else
                                              rnd.choice([p for p in people if p != w.name]) if wrong else w.name}
                    k["last"] = t
                    seen.append({"id": k["id"], "name": k["says"] if t - k["from"] > 3 else None, "up": w.h > 0.9,
                                 "spot": (spot[0] + rnd.gauss(0, 0.01), spot[1] + rnd.gauss(0, 0.015))})
                if t - late >= t0:
                    b.camera(room, t, seen)
                for x in b.rooms[room].bodies:
                    if x.cam is not None and not x.track and i % 10 == 0:
                        who = next((n for n, k in tracks.items() if k["id"] == x.cam), None)
                        truth.setdefault(x.id, []).append((t, who))
        if i % 10 == 0:
            out += b.decisions(t)
    b.finish(t)
    b.fell = [w.fell - t0 for w in walkers if w.fell is not None]
    mark = {}
    for body, room, a, z, name, _ in b.keep_settled:
        for at, who in truth.get(body, []):
            if a <= at < z:
                m = mark.setdefault(room, {"right": 0, "wrong": 0, "someone": 0})
                m["someone" if name is None else "right" if name == who else "wrong"] += 1
    return mark, out, b, t0


def job(j):
    mark, out, b, t0 = play(*j)
    fits = [r.fit and {k: r.fit[k] for k in ("error", "delay", "fits")} for r in b.rooms.values() if r.tracker and "camera" in r.sensors]
    return mark, [dict(d, t=round(d["t"] - t0)) for d in out], b.errors, fits, b.fell


def demo(path=None):
    mark, out, b, t0 = play("both", ["Ana", "Raj"], 3.0, 3, True)
    print("SIMULATED: three hours in a pretend home. Camera and radar in the living room, radar in the bedroom and the bathroom."
          " Ana falls in the bathroom.")
    for x in B.package(b.home):
        print("  " + x)
    for d in out:
        print("  %d:%02d  %s" % ((d["t"] - t0) // 60, (d["t"] - t0) % 60, B.sentence(d)))
    print("  (nothing was sent to anyone)")
    for room, m in mark.items():
        n = sum(m.values())
        print("  %-8s named right %d%%, wrong %d%%, \"someone\" %d%% of the time" % ((room,) + tuple(100 * m[k] / n for k in ("right", "wrong", "someone"))))
    if path:
        with open(path, "w") as f:
            json.dump({"mark": mark, "decisions": out}, f, indent=1)


def main():
    homes = [("radar", ["Ana"]), ("camera", ["Ana"]), ("both", ["Ana"]), ("radar", ["Ana", "Raj"]), ("camera", ["Ana", "Raj"]), ("both", ["Ana", "Raj"])]
    n, hours = 10, 4.0
    first = int(sys.argv[sys.argv.index("--first") + 1]) if "--first" in sys.argv else 1000
    homes = [h + (1.0,) for h in homes] + [("radar", ["Ana"], 2.0), ("both", ["Ana", "Raj"], 2.0)]
    jobs = [(p, who, hours, first + s, True, 0.05, 1798000000.0, 0.4, rough) for p, who, rough in homes for s in range(n)]
    with multiprocessing.Pool() as pool:
        res = pool.map(job, jobs, chunksize=1)
    rows = []
    print("SIMULATED, from the radar's dots and the camera's spots up. %d homes of %g h each; near the end Ana falls once, in the bathroom." % (n, hours))
    for i, (p, who, rough) in enumerate(homes):
        part, rooms = res[i * n:(i + 1) * n], {}
        for mark, *_ in part:
            for r, m in mark.items():
                for k, v in m.items():
                    rooms.setdefault(r, {"right": 0, "wrong": 0, "someone": 0})[k] += v
        alerts = [(d, fell) for _, out, _, _, fell in part for d in out if d["do"] == "alert"]
        falls = sum(len(x[4]) for x in part)
        found = [d["t"] - f for d, fell in alerts for f in fell if d["room"] == "bath" and 0 <= d["t"] - f < 300]
        named = [d["name"] for d, _ in alerts]
        named = {"right": named.count("Ana"), "someone": named.count(None), "wrong": len(named) - named.count("Ana") - named.count(None)}
        rows.append({"package": p, "names_on_alerts": named, "rough": rough, "people": len(who), "rooms": rooms, "falls": falls, "found_after_s": [round(x) for x in found], "other_alerts": len(alerts) - len(found),
                     "errors": sum(len(x[2]) for x in part), "fits": [f for x in part for f in x[3]]})
        print("%-7s %-12s %s" % (p, " and ".join(who), "(a radar twice as rough)  " if rough > 1 else "") + "   ".join("%s: right %d%% wrong %d%%" % (
            r, 100 * m["right"] / sum(m.values()), 100 * m["wrong"] / sum(m.values())) for r, m in sorted(rooms.items())))
        print("        falls: %d   alerts about them: %d (after %s s)   other alerts: %d   name on the alert: %s   mistakes caught in naming: %d   lined up: %s" % (
            falls, len(found), ", ".join("%d" % x for x in found) or "-", rows[-1]["other_alerts"],
            ", ".join("%d %s" % (v, k) for k, v in named.items()), rows[-1]["errors"],
            ", ".join("%.2f m" % f["error"] if f else "no" for f in rows[-1]["fits"]) or "-"))
    if "--out" in sys.argv:
        with open(sys.argv[sys.argv.index("--out") + 1], "w") as f:
            json.dump(rows, f, indent=1)
    for _, _, errors, *_ in res:
        for _, e in errors[:1]:
            print(e)


if __name__ == "__main__":
    main()
