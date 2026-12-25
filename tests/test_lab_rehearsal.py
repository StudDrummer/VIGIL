"""LAB_REHEARSAL_V1: the whole fall lab and recognition lab, start to finish, with a stand-in camera, database and
clock: every trial, stopping before the falls, carrying on later, night, two people, and a second run."""
import builtins
import datetime
import glob
import json
import os
import sqlite3
import sys
import tarfile
import tempfile
import time as real

HOME = tempfile.mkdtemp()
BASE = os.path.join(HOME, "passive-health-moniter")
os.makedirs(BASE)
os.environ.update(HOME=HOME, VIGIL_JETSON_DIR=BASE)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fall_lab as L  # noqa: E402
import identity_lab as I  # noqa: E402

L.FLAG, L.LAB_FLAG = os.path.join(HOME, "probe"), os.path.join(HOME, "lab")
db = sqlite3.connect(L.DB)
db.execute("CREATE TABLE alerts (id INTEGER PRIMARY KEY, alert_type TEXT, detected_at TEXT, payload TEXT)")
db.execute("CREATE TABLE persons (id TEXT, name TEXT)")
db.executemany("INSERT INTO persons VALUES (?,?)", [("a", "Rushil"), ("b", "Shivani")])
db.commit()


class World:
    """A camera that sees every fall 5 s in, alerts 4 s later, and keeps the last 40 s of stick figures."""
    now, falls, due, quiet_broken, miss = real.time(), [], [], 0, False


def sleep(s):
    W = World
    W.now += s
    for at in [a for a in W.due if a <= W.now]:
        W.due.remove(at)
        W.quiet_broken += not os.path.exists(L.LAB_FLAG)
        db.execute("INSERT INTO alerts (alert_type, detected_at, payload) VALUES ('fall',?,'{}')",
                   (datetime.datetime.fromtimestamp(at).isoformat(),))
        db.commit()
    if os.path.exists(L.FLAG):
        name = open(L.FLAG).read()
        os.remove(L.FLAG)
        json.dump({"label": name, "t": W.now, "from": W.now - 40, "tracks": {}}, open(os.path.join(L.PROBES, name + ".json"), "w"))


class Clock:
    time, sleep = staticmethod(lambda: World.now), staticmethod(sleep)
    strftime = staticmethod(lambda f: real.strftime(f, real.localtime(World.now)))


L.time = Clock
START = L.countdown


def countdown(s, msg, each=None):
    if msg == "go" and World.trial[1]:
        World.falls.append((World.trial[0], World.now + 5))
        World.due.append(World.now + 9)
    START(s, msg, each)


L.countdown = countdown
SAY = {"stop_at": None, "resume": "", "asked": 0}
DAY = list(L.TRIALS)


def run(*args, stop_at=None, resume=""):
    L.TRIALS = list(DAY)
    seen = {"n": 0}

    def ask(q=""):
        if "Continue the last run" in q:
            SAY["asked"] += 1
            seen["n"] = int(q.split("trial ")[1].split("?")[0]) - 1 if resume != "n" else 0
            return resume
        if "start within" in q:
            seen["n"] += 1
            World.trial = L.TRIALS[seen["n"] - 1]
            if stop_at == seen["n"]:
                raise KeyboardInterrupt
        return ""
    builtins.input, sys.argv = ask, ["fall_lab.py", *args]
    L.main()


def saved(n="lab_results.json"):
    return json.load(open(os.path.join(L.PROBES, n)))


def test_day():
    run(stop_at=9)                                                       # alone: everything before the first fall
    assert len(saved()) == 8 and not any(r["is_fall"] or r["alerted"] for r in saved())
    run()                                                                # later, with an adult: carries on at 9
    r = saved()
    assert SAY["asked"] == 1 and [x["label"] for x in r] == [t[0] for t in DAY]
    assert all(x["right"] for x in r), [x for x in r if not x["right"]]
    assert all(8 <= x["first_alert_s"] <= 13 for x in r if x["is_fall"])  # timed from the start of the trial
    assert World.quiet_broken == 0 and not os.path.exists(L.LAB_FLAG)     # phones quiet during, not after
    assert os.path.exists(HOME + "/vigil_fall_lab.tar.gz")


def test_every_fall_is_in_a_recording():
    recs = [json.load(open(p)) for p in glob.glob(L.PROBES + "/*.json") if "results" not in p]
    for label, at in World.falls:
        assert any(label in x["label"] and x["from"] <= at <= x["t"] for x in recs), "the fall itself was not recorded: " + label


def test_second_run_keeps_the_first():
    first = saved()
    run("--two-people")                                                  # offers only the extra trial
    assert saved()[:19] == first and saved()[19]["label"] == "fall_two_people"
    whole = saved()
    run(stop_at=3)                                                       # the lab again, from the start
    assert len(saved()) == 2
    kept = [json.load(open(p)) for p in glob.glob(L.PROBES + "/lab_results_*.json")]
    assert whole in kept, "the first run's scores were lost"
    run("--night", stop_at=4)
    assert len(saved("lab_results_night.json")) == 3 and len(saved()) == 2
    with tarfile.open(HOME + "/vigil_fall_lab.tar.gz") as t:
        n = t.getnames()
    assert not any("videos" in x for x in n) and sum("lab_results" in x for x in n) >= 3, n


def test_recognition_lab():
    I.time = Clock
    I.IN_VIEW = HOME + "/view.json"
    I.ROUTINE = [(s, 3) for s, _ in I.ROUTINE]
    answers = iter(["rushil, Shivanni", "rushil,shivani ", "", "", "n"])     # a typo, then small letters
    who = {"id": None}

    def ask(q=""):
        who["id"] = "a" if "Rushil alone" in q else "b" if "Shivani alone" in q else who["id"]
        return next(answers)
    builtins.input = ask
    I.sample = lambda m: ([m[who["id"]]], 0)
    sys.argv = ["identity_lab.py"]
    I.main()
    r = json.load(open(BASE + "/identity_lab_results.json"))
    assert r["people"] == ["Rushil", "Shivani"], r["people"]
    assert [t["score"]["right"] for t in r["trials"]] == [1.0, 1.0]


def test_quick_alone():
    """QUICK_LAB_V1: hands-free; short rests only where nothing can be hidden; a miss is repeated once."""
    I.time = Clock
    I.sample = lambda m: ([m["a"]], 0)
    L.TRIALS = list(DAY)
    World.falls.clear()
    real_trial, starts = L.one_trial, []

    def trial(i, label, is_fall, secs, clip, stamp, tick=None):
        World.trial = (label, is_fall and label != "fall_sideways")      # the camera misses this one once
        starts.append((label, World.now, secs))
        return real_trial(i, label, is_fall, secs, clip, stamp, tick)
    L.one_trial = trial
    builtins.input = lambda q="": "Rushil" if "take part" in q else ""
    sys.argv, began = ["fall_lab.py", "--quick"], World.now
    L.main()
    r = saved("lab_results_quick.json")
    assert [x["label"] for x in r] == [t[0] for t in DAY] + ["fall_sideways_again"], [x["label"] for x in r]
    assert [x["label"] for x in r if not x["right"]] == ["fall_sideways"]
    assert all(x["who"]["right"] == 1.0 for x in r)
    for (l, t0, _s), x, (_l2, t1, _s2) in zip(starts, r, starts[1:]):
        if x["alerted"]:
            assert t1 - (t0 + x["first_alert_s"]) >= 30, "the next trial could be hidden after " + l
    assert (World.now - began) / 60 < 23, (World.now - began) / 60
    assert World.quiet_broken == 0 and not os.path.exists(L.LAB_FLAG)
    # stopped half way at night: the same command carries on, and only the 12 dark trials run
    L.TRIALS, n = list(DAY), {"n": 0}

    def stop(*a, **k):
        n["n"] += 1
        if n["n"] == 4:
            raise KeyboardInterrupt
        return trial(*a, **k)
    L.one_trial = stop
    sys.argv = ["fall_lab.py", "--quick", "--night"]
    L.main()
    assert len(saved("lab_results_quick_night.json")) == 3
    L.TRIALS, L.one_trial, began = list(DAY), trial, World.now
    L.main()
    r = saved("lab_results_quick_night.json")
    assert len({x["label"] for x in r}) == 12 and all("_night" in x["label"] for x in r), [x["label"] for x in r]
    assert len({x["probe"] for x in r}) == len(r)
    L.one_trial = real_trial


def test_quick_late_false_alarm_counts():
    """An alert that arrives in the rest belongs to the trial before it, and the rest becomes long again."""
    L.TRIALS = list(DAY[:2])
    real_trial, starts = L.one_trial, []

    def trial(i, label, is_fall, secs, clip, stamp, tick=None):
        World.trial = (label, False)
        starts.append(World.now)
        out = real_trial(i, label, is_fall, secs, clip, stamp, tick)
        if label == "walk":
            World.due.append(World.now + 3)
        return out
    L.one_trial = trial
    sys.argv = ["fall_lab.py", "--quick"]
    L.main()
    L.one_trial = real_trial
    r = saved("lab_results_quick.json")
    assert r[0]["late"] and not r[0]["right"] and [x["label"] for x in r][-1] == "walk_again", r
    assert starts[1] - starts[0] > 20 + 30


def test_quick_repeat_key():
    """r during the rest throws the spoiled take away and does that trial again."""
    L.TRIALS, keys = list(DAY[:2]), iter(["r"])
    real_typed, count = L.typed, {"n": 0}

    def typed(w):
        Clock.sleep(w)
        count["n"] += 1
        return next(keys, None) if count["n"] == 15 else None
    L.typed = typed
    World.trial = ("walk", False)
    L.main()
    L.typed = real_typed
    r = saved("lab_results_quick.json")
    assert [x["label"] for x in r] == ["walk", "sit_chair_fast"], r


def test_redo_only_what_failed():
    """REDO_V1: only the trials that went wrong, with their own results; the first run's scores stay."""
    first = [{"label": l, "is_fall": True, "alerted": ok, "right": ok, "probe": l, "finished": True} for l, ok in (
        ("fall_sideways_night", True), ("fall_toward_camera_night", False), ("fall_behind_furniture_night", False),
        ("fall_toward_camera_night_again", True), ("fall_behind_furniture_night_again", False))]
    path = os.path.join(L.PROBES, "lab_results_quick_night.json")
    json.dump(first, open(path, "w"))
    L.TRIALS, real_trial = list(DAY), L.one_trial

    def trial(i, label, is_fall, secs, clip, stamp, tick=None):
        World.trial = (label, is_fall)
        return real_trial(i, label, is_fall, secs, clip, stamp, tick)
    L.one_trial = trial
    sys.argv = ["fall_lab.py", "--quick", "--night", "--redo"]
    L.main()
    L.one_trial = real_trial
    assert [x["label"] for x in saved("lab_results_quick_night_redo.json")] == ["fall_toward_camera_night", "fall_behind_furniture_night"]
    assert json.load(open(path)) == first


def test_half_clip_is_dropped():
    v = os.path.join(HOME, "videos")
    os.makedirs(v, exist_ok=True)
    for n in ("x_01_walk", "x_02_fall_forward"):
        for e in (".mp4", ".mp4.json"):
            open(os.path.join(v, n + e), "w").close()
        L.drop_half_clip(os.path.join(v, n + ".mp4"), [{"probe": "x_01_walk"}])
    assert sorted(os.listdir(v)) == ["x_01_walk.mp4", "x_01_walk.mp4.json"], os.listdir(v)


if __name__ == "__main__":
    bad = 0
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            try:
                f()
                sys.stderr.write("ok %s\n" % k)
            except (AssertionError, StopIteration) as e:
                bad += 1
                sys.stderr.write("FAILED %s: %s\n" % (k, str(e)[:300]))
    sys.exit(bad)
