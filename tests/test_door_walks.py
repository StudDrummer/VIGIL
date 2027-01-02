"""DOOR_WALKS_V1: 20 walks through a door, scored at the moment the person leaves the picture; stopping and carrying on loses nothing."""
import builtins
import json
import os
import sqlite3
import sys
import tarfile
import tempfile

HOME = tempfile.mkdtemp()
BASE = os.path.join(HOME, "passive-health-moniter")
os.makedirs(BASE)
os.environ.update(HOME=HOME, VIGIL_JETSON_DIR=BASE)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import identity_lab as I  # noqa: E402

db = sqlite3.connect(os.path.join(BASE, "vigil.db"))
db.execute("CREATE TABLE persons (id TEXT, name TEXT)")
db.executemany("INSERT INTO persons VALUES (?,?)", [("a", "Rushil"), ("b", "Shivani")])
db.commit()
JS = os.path.join(BASE, "door_walks.json")


class W:
    now, start, who, n, last_name, stays, asked = 1000.0, 0.0, None, 0, {}, set(), []


class Clock:
    time = staticmethod(lambda: W.now)
    strftime = staticmethod(lambda f: "0102_120000")

    @staticmethod
    def sleep(s):
        W.now += s


I.time = Clock


def sample(_idmap):
    t = W.now - W.start
    if t < 2 or (t > 10 and W.n not in W.stays):
        return [], 0
    name = W.last_name.get(W.n, W.who) if t > 9 else W.who          # the name can go wrong just before the door
    return ([name], 0) if name else ([], 1)


def run(stop_at=None, spoiled=(), resume="", people="rushil, shivani"):
    spoiled = set(spoiled)

    def ask(q=""):
        W.asked.append(q)
        if "take part" in q:
            return people if isinstance(people, str) else people.pop(0)
        if "Continue from" in q:
            return resume
        if "walk in" in q:
            W.n = int(q.split("[")[1].split("/")[0])
            if W.n == stop_at:
                raise KeyboardInterrupt
            W.who, W.start = q.split("] ")[1].split(":")[0], W.now
        if "Did only" in q and W.n in spoiled:
            spoiled.discard(W.n)
            return "n"
        return ""
    builtins.input, sys.argv, I.sample = ask, ["identity_lab.py", "--doors"], sample
    I.main()
    return json.load(open(JS))


def test_score():
    see = lambda *x: [(i, s, u) for i, (s, u) in enumerate(x)]
    assert I.door_result(see(([], 0)), "Ana") == "not seen"
    assert I.door_result(see((["Bo"], 0), (["Ana"], 0), ([], 0)), "Ana") == "right"
    assert I.door_result(see((["Ana"], 0), (["Bo"], 0), ([], 0)), "Ana") == "wrong"
    assert I.door_result(see((["Ana"], 0), ([], 1)), "Ana") == "unsure"
    assert I.door_result(see((["?"], 0)), "Ana") == "unsure"


def test_order_is_fair_and_fixed():
    o = I.walk_order(["Rushil", "Shivani"])
    assert o.count("Rushil") == o.count("Shivani") == 10 and o == I.walk_order(["Rushil", "Shivani"])
    assert o != ["Rushil", "Shivani"] * 10


def test_twenty_walks_stopped_half_way():
    other = {"Rushil": "Shivani", "Shivani": "Rushil"}
    order = I.walk_order(["Rushil", "Shivani"])
    W.last_name = {3: other[order[2]], 5: None}
    r = run(stop_at=8, spoiled=[4])
    assert len(r["walks"]) == 7 and len(r["again"]) == 1
    r = run()
    assert len(r["walks"]) == 20 and [w["who"] for w in r["walks"]] == order
    said = [w["said"] for w in r["walks"]]
    assert (said.count("right"), said[2], said[4]) == (18, "wrong", "unsure"), said
    with tarfile.open(os.path.join(HOME, "vigil_door_walks.tar.gz")) as tz:
        assert tz.getnames() == ["door_walks.json"]


def test_a_new_run_keeps_the_old_one_and_needs_two_people():
    W.last_name = {}
    r = run(stop_at=2, people=["rushil", "rushil, rushil", "rushil, shivani"])
    assert len(r["walks"]) == 1
    assert len(json.load(open(os.path.join(BASE, "door_walks_0102_120000.json")))["walks"]) == 20


def test_somebody_who_does_not_leave_is_not_counted():
    W.stays, before = {2}, len(W.asked)
    real = I.door_walk

    def walk(m):
        out = real(m)
        W.stays.clear()                       # the second time they do leave
        return out
    I.door_walk = walk
    r = run(stop_at=3)
    I.door_walk = real
    assert len(r["walks"]) == 2 and sum("[2/20]" in q for q in W.asked[before:]) == 2


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            print("ok  ", k)
