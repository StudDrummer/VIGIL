#!/usr/bin/env python3
"""
SIM_WHO_V1: SIMULATED homes, to find out how often who.py gives the right name, a wrong one, or "someone".
    python3 sim_who.py                  every home and package, a few minutes
    python3 sim_who.py --days 3         quicker and rougher
Nothing here is a measurement. People, doors and sensor mistakes are invented, and the invented home does not follow the numbers
who.py assumes: stays are long-tailed, people turn round, radars invent people and lose them, a camera that is wrong stays wrong.
"""
import argparse
import heapq
import json
import math
import multiprocessing
import random
import sys

from who import OUTSIDE, Home, Who

ROOMS = ("living", "kitchen", "bedroom", "bathroom")
DOORS = [["outside", "living"], ["living", "kitchen"], ["living", "hall"], ["hall", "bedroom"], ["hall", "bathroom"]]
WAY = {("living", "bedroom"): ["hall"], ("living", "bathroom"): ["hall"], ("bedroom", "bathroom"): ["hall"],
       ("kitchen", "bedroom"): ["living", "hall"], ("kitchen", "bathroom"): ["living", "hall"], ("kitchen", "living"): []}
PACKAGES = {"radar": {r: ["radar"] for r in ROOMS}, "camera": {"living": ["camera"], "kitchen": ["camera"]},
            "hall": {"living": ["camera"], "hall": ["camera"], "kitchen": ["radar"], "bedroom": ["radar"], "bathroom": ["radar"]},
            "both": {"living": ["camera"], "kitchen": ["camera"], "bedroom": ["radar"], "bathroom": ["radar"]}}
HOMES = {"one person": (["Ana"], 0), "one person and a carer": (["Ana"], 1), "couple": (["Ana", "Raj"], 0),
         "couple and a carer": (["Ana", "Raj"], 1), "family of four": (["Ana", "Raj", "Mia", "Sam"], 0)}
# invented sensor mistakes
BASE = {"look_wrong": 0.05, "look_unsure": 0.3, "missed": 0.03, "stuck": 0.03, "wrong_door": 0.03, "close_h": 3.0, "swap": 0.2,
        "lost_h": 0.15, "ghosts_day": 1.0, "sides": 0.0}


FIRST = 500                                            # homes 0 to 10 were used while writing who.py; these it had never seen


def way(a, b):
    if a == OUTSIDE or b == OUTSIDE:
        other = b if a == OUTSIDE else a
        mid = [] if other == "living" else ["living"] + (["hall"] if other in ("bedroom", "bathroom") else [])
        return mid if a == OUTSIDE else mid[::-1]
    return WAY[(a, b)] if (a, b) in WAY else WAY[(b, a)][::-1]


def long_tail(rnd, middle, spread=0.9):
    return middle * math.exp(rnd.gauss(0, spread))


def itinerary(rnd, days, carer=False):
    """[(room, in, out)] for one person, halls included."""
    out, end = [], days * 86400
    stays = []
    if carer:
        for d in range(days):
            t, stop = d * 86400 + rnd.uniform(9, 11) * 3600, 0
            stop = t + rnd.uniform(1, 2) * 3600
            room = "living"
            while t < stop:
                s = min(long_tail(rnd, 400), stop - t)
                stays.append((room, t, t + s))
                t += s
                room = rnd.choice([r for r in ROOMS if r != room])
            stays.append((OUTSIDE, stop, stop))
    else:
        t, room = 0.0, "bedroom"
        wake, bed = rnd.uniform(6, 8) * 3600, rnd.uniform(21.5, 23.5) * 3600
        while t < end:
            clock = t % 86400
            if clock < wake or clock > bed:            # night: bed, and now and then the bathroom
                if room != "bedroom":
                    room, s = "bedroom", 0
                s = min(long_tail(rnd, 3 * 3600, 0.5), (wake - clock) % 86400)
                stays.append(("bedroom", t, t + s))
                t += s
                if (t % 86400) < wake - 60:
                    s = long_tail(rnd, 240, 0.4)
                    stays.append(("bathroom", t, t + s))
                    t += s
                else:
                    room, t = "bathroom", t + 1
                    s = long_tail(rnd, 500, 0.4)
                    stays.append((room, t, t + s))
                    t += s
                    wake, bed = rnd.uniform(6, 8) * 3600, rnd.uniform(21.5, 23.5) * 3600
                continue
            room = rnd.choices(["living", "kitchen", "bedroom", "bathroom", OUTSIDE], [5, 4, 1.5, 2.5, 1])[0]
            middle = {"living": 1500, "kitchen": 700, "bedroom": 500, "bathroom": 260, OUTSIDE: 5400}[room]
            s = min(long_tail(rnd, middle), 5 * 3600)
            stays.append((room, t, t + s))
            t += s
    at, last = 0.0, None
    for room, a, b in stays:                           # put the walking in between
        if room == last:
            out[-1] = (room, out[-1][1], max(out[-1][2], b))
            at = max(at, b)
            continue
        at = max(at, a)
        for m in ([] if last is None else way(last, room)) if not (carer and last in (None, OUTSIDE)) else way(OUTSIDE, room):
            s = max(1.0, rnd.gauss(4, 1.5)) if rnd.random() > 0.04 else long_tail(rnd, 60)
            out.append((m, at, at + s))
            at += s
        b = max(b, at + 2)
        if room != OUTSIDE:
            out.append((room, at, b))
        elif not carer:
            out.append((room, at, b))
        at, last = b, room
    return out


def door_between(path, i, step):
    """The room on the other side of the door used when entering (step -1) or leaving (+1) stay i."""
    j = i + step
    return path[j][0] if 0 <= j < len(path) else (None if step < 0 else OUTSIDE)


def sense(rnd, people, sensors, k, days):
    """Turns truth into what the sensors report: [(time, order, what, ...)] and who each seg really was: {seg: [(from, who)]}."""
    ev, truth, n, here = [], {}, 0, {r: [] for r in sensors}
    for who, path in people.items():
        for i, (room, a, b) in enumerate(path):
            if room not in sensors:
                continue
            short = b - a < 1.5 or "radar" in sensors[room] and rnd.random() < k["missed"]
            if short:
                continue
            t = a + rnd.expovariate(2.0)
            door = door_between(path, i, -1)
            if door and rnd.random() < k["wrong_door"]:
                door = rnd.choice(["living", "hall", "kitchen", "bedroom", None])
                door = door if door != room else None
            while t < b - 1:
                n += 1
                seg, truth["s%d" % n] = "s%d" % n, [(t, who)]
                ev.append((t, 1, "born", seg, room, door))
                if b - t > 10 and rnd.random() < 0.8:
                    ev.append((t + 5, 2, "moved", seg))
                lost = t + rnd.expovariate(k["lost_h"] / 3600) if k["lost_h"] else b
                end = min(b, lost)
                here[room].append((t, end, seg, who))
                if "radar" in sensors[room] and end - t > 120:
                    ev.append((rnd.uniform(t + 60, end), 2, "faded", seg, True))
                if end < b:
                    ev.append((end, 0, "gone", seg, None))
                    t, door = end + rnd.expovariate(1 / 120.0), None
                    continue
                out = door_between(path, i, 1)
                if "radar" in sensors[room] and rnd.random() < k["stuck"]:
                    ev.append((b + 2, 2, "faded", seg, True))
                    ev.append((b + 1800, 0, "gone", seg, None))
                else:
                    if rnd.random() < k["wrong_door"]:
                        out = None
                    ev.append((b, 0, "gone", seg, out))
                break
    for room, kinds in sensors.items():
        if "radar" in kinds:
            for _ in range(sum(rnd.random() < k["ghosts_day"] / 24 for _ in range(24 * days))):
                n, t = n + 1, rnd.uniform(0, days * 86400)
                truth["s%d" % n] = [(t, "nobody")]
                ev += [(t, 1, "born", "s%d" % n, room, None), (t + rnd.uniform(10, 120), 0, "gone", "s%d" % n, None)]
    # two people close together in one room: now and then the sensor swaps them for good
    def awake(t):
        return 6.5 <= t / 3600 % 24 <= 23
    for room, segs in here.items():
        segs.sort()
        for i, (a0, a1, sa, _) in enumerate(segs):
            for b0, b1, sb, _ in segs[i + 1:]:
                t, off = max(a0, b0), min(a1, b1)
                if t < off - 30 and k["close_h"]:      # coming and going is when people pass each other
                    ev += [(x, 2, "close", sa, sb, rnd.random() < k["swap"]) for x in (t + 5, off - 5) if rnd.random() < 0.4]
                while k["close_h"]:
                    t += rnd.expovariate(k["close_h"] / 3600)
                    if t >= min(a1, b1) - 1:
                        break
                    if not awake(t) and rnd.random() > 0.05:
                        continue                       # asleep: nobody moves
                    swapped = rnd.random() < k["swap"]
                    ev.append((t, 2, "close", sa, sb, swapped))
    ev = [(e[0], e[1], i) + e[2:] for i, e in enumerate(ev) if e[0] < days * 86400]      # i: so equal times never compare further
    heapq.heapify(ev)
    return ev, truth


def camera_says(rnd, who, residents, k):
    if who not in residents:
        return rnd.choice(residents) if rnd.random() < 0.1 else None
    if rnd.random() < k["look_unsure"]:
        return None
    others = [r for r in residents if r != who]
    return rnd.choice(others) if others and rnd.random() < k["look_wrong"] else who


def run(seed, home, package, days, k):
    rnd = random.Random(seed)
    residents, carers = HOMES[home]
    sensors = PACKAGES[package]
    people = {p: itinerary(rnd, days) for p in residents}
    if len(residents) > 2:                             # the children have a room of their own
        people.update({p: [("bedroom2" if room == "bedroom" else room, a, b) for room, a, b in people[p]] for p in residents[2:]})
        sensors = dict(sensors, **{"bedroom2": sensors["bedroom"]}) if "bedroom" in sensors else sensors
    people.update({"carer%d" % c: itinerary(rnd, days, True) for c in range(carers)})
    ev, truth = sense(rnd, people, sensors, k, days)
    brain = Who(Home({"people": residents, "rooms": dict({r: [] for r in ROOMS + ("hall", "bedroom2")}, **sensors),
                      "doors": DOORS + [["hall", "bedroom2"]]}))
    now = {}                                           # body -> what the sensor calls it; the two change places when it mixes them up
    live, last_out, rule, t, no = {}, [], {}, 0.0, 0
    ticks, turn = 0, {}                                # turn: a new look after people crossed replaces the old one

    def later(at, order, *what):
        nonlocal no
        no -= 1
        heapq.heappush(ev, (at, order, no) + what)

    def start_looking(at, seg):
        turn[seg] = turn.get(seg, 0) + 1
        later(at, 3, "look", seg, turn[seg], None, 0)

    def beds(t, seg):                                  # lying on "their" side, which now and then is the other one
        who = truth[seg][-1][1]
        if k["sides"] and live[seg] == "bedroom" and who in residents[:2] and len(residents) > 1 and not 7 <= t / 3600 % 24 <= 21:
            side = who if rnd.random() < k["sides"] else residents[1 - residents.index(who)]
            later(t + 60, 4, "habit", seg, side)
    while ev:
        t, _, _, what, *more = heapq.heappop(ev)
        if t > days * 86400:
            break                                      # the camera would go on looking for ever
        if t > ticks:
            ticks = t + 300
            brain.tick(t)
        if what == "born":
            seg, room, door = more
            now[seg] = seg
            live[seg] = room
            brain.born(seg, t, room, door)
            beds(t, seg)
            if "camera" in sensors[room]:
                start_looking(t + 1, seg)
            else:                                      # the simple rule to beat: the last name that walked out of a camera's view
                rule[seg] = next((name for at, name in reversed(last_out) if t - at < 30), None)
        elif what == "look" and more[0] in live and turn[more[0]] == more[1]:
            seg, _, says, count = more
            who = truth[seg][-1][1]
            if count == 0 or rnd.random() < 0.02:      # a camera that is wrong stays wrong, with few exceptions
                says = camera_says(rnd, who, residents, k)
            rule[seg] = says or rule.get(seg)
            brain.look(seg, says)
            later(t + 20 * 2 ** min(count, 6), 3, "look", seg, turn[seg], says, count + 1)
        elif what == "habit" and more[0] in live:
            brain.habit(*more)
        elif what == "moved" and now.get(more[0]) in live:
            brain.moved(now[more[0]])
        elif what == "faded" and now.get(more[0]) in live:
            brain.faded(now[more[0]], more[1])
        elif what == "gone" and now.get(more[0]) in live:
            seg = now.pop(more[0])
            room = live.pop(seg)
            if "camera" in sensors[room] and rule.get(seg):
                last_out.append((t, rule[seg]))
            brain.gone(seg, t, more[1])
        elif what == "close" and now.get(more[0]) in live and now.get(more[1]) in live:
            x, y, swapped = more
            a, b = now[x], now[y]
            if swapped:
                now[x], now[y] = b, a
                wa, wb = truth[a][-1][1], truth[b][-1][1]
                truth[a].append((t, wb))
                truth[b].append((t, wa))
            brain.close(a, b, t)
            if k["sides"] and live[a] == "bedroom":
                beds(t, a)
                beds(t, b)
            for s in (a, b):
                if "camera" in sensors[live[s]]:
                    start_looking(t + 2, s)
    for seg in list(live):
        brain.gone(seg, t)
    brain.tick(t + 1e9)
    got = {m: {"right": 0.0, "wrong": 0.0, "someone": 0.0} for m in ("seconds", "visits", "rule")}
    for seg, room, a, b, name, _ in brain.settled:
        if package in ("both", "hall") and "radar" not in sensors[room]:
            continue                                   # the question is the rooms without a camera
        parts = truth[seg]
        for (x, who), (y, _) in zip(parts, parts[1:] + [(1e18, None)]):
            s = max(0.0, min(b, y) - max(a, x))
            if who in residents and s:
                got["seconds"]["someone" if name is None else "right" if name == who else "wrong"] += s
                r = rule.get(seg)
                got["rule"]["someone" if r is None else "right" if r == who else "wrong"] += s
        who = max((min(b, y) - max(a, x), w) for (x, w), (y, _) in zip(parts, parts[1:] + [(1e18, None)]))[1]
        if room == "bathroom" and (who in residents or name):
            got["visits"]["someone" if name is None else "right" if name == who else "wrong"] += 1
    return got


def many(home, package, days, seeds, **change):
    k, add = dict(BASE, **change), {}
    for seed in range(FIRST, FIRST + seeds):
        for part, v in run(seed, home, package, days, k).items():
            for key, x in v.items():
                add[(part, key)] = add.get((part, key), 0.0) + x
    out = {}
    for part in ("seconds", "visits", "rule"):
        total = sum(add[(part, key)] for key in ("right", "wrong", "someone")) or 1
        out[part] = {key: round(add[(part, key)] / total, 4) for key in ("right", "wrong", "someone")}
        named = add[(part, "right")] + add[(part, "wrong")]
        out[part]["wrong_if_named"] = round(add[(part, "wrong")] / named, 4) if named else None
    return out


def _job(j):
    return many(j[0], j[1], j[2], j[3], **j[4])


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--homes", type=int, default=6)
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    print("SIMULATED homes. Share of a resident's time in rooms WITHOUT a camera (with 'camera': the rooms with one).")
    rows = []
    jobs = [(h, p, {}) for h in HOMES for p in PACKAGES]
    jobs += [("couple", "both", {"look_wrong": e}) for e in (0.0, 0.1, 0.2)] + [("couple", "both", {"swap": s}) for s in (0.0, 0.5)]
    jobs += [(h, p, {"sides": 0.92}) for h in ("couple", "couple and a carer", "family of four") for p in ("radar", "both", "hall")]
    jobs += [("couple", "both", {"missed": 0.1, "stuck": 0.1, "ghosts_day": 4.0, "lost_h": 0.5})]
    print("%-24s %-7s %-44s %6s %6s %8s | bathroom visits: %6s %6s | simple rule: %6s %6s" % ("home", "package", "changed", "right", "wrong", "someone", "right", "wrong", "right", "wrong"))
    pool = multiprocessing.Pool()
    for (home, package, change), r in zip(jobs, pool.imap(_job, [(h, p, args.days, args.homes, c) for h, p, c in jobs])):
        rows.append({"home": home, "package": package, "change": change, "result": r})
        s, u = r["seconds"], r["rule"]
        print("%-24s %-7s %-44s %5.1f%% %5.1f%% %7.1f%% |                  %5.1f%% %5.1f%% |              %5.1f%% %5.1f%%" % (
            home, package, " ".join("%s=%g" % c for c in change.items()), 100 * s["right"], 100 * s["wrong"], 100 * s["someone"], 100 * r["visits"]["right"], 100 * r["visits"]["wrong"],
            100 * u["right"], 100 * u["wrong"]), flush=True)
    pool.close()
    if args.out:
        with open(args.out, "w") as f:
            json.dump(rows, f, indent=1)


if __name__ == "__main__":
    sys.exit(main())
