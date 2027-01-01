#!/usr/bin/env python3
"""HOME_BRAIN_V1: one box with cameras, radars or both (relay/home/). No sensor, no network."""
import json
import math
import os
import random
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
for d in ("home", "radar"):
    sys.path.insert(0, os.path.join(HERE, "..", "relay", d))
import brain as B  # noqa: E402
import breath  # noqa: E402
import room_radar as rr  # noqa: E402
import sim_breath  # noqa: E402
import sim_home  # noqa: E402
import sim_line_up  # noqa: E402
import usual as U  # noqa: E402
from falls import MAYBE, SURE, Judge  # noqa: E402
from line_up import line_up, where  # noqa: E402
from who import Home, HomeError, Who  # noqa: E402

HOUSE = {"people": ["Ana", "Raj"], "rooms": {"living": ["camera"], "hall": [], "bath": ["radar"], "bed": ["radar"]},
         "doors": [["outside", "living"], ["living", "hall"], ["hall", "bath"], ["hall", "bed"]]}
ALONE = dict(HOUSE, people=["Ana"])
T0 = 1798000000.0


def refuses(conf, word):
    try:
        B.Brain(conf) if "details" in conf else Home(conf)
    except HomeError as e:
        assert word in str(e), e
        return
    raise AssertionError("accepted: %s" % conf)


def couple():
    """Ana and Raj both in the living room, each named by the camera three times over."""
    w = Who(Home(HOUSE))
    for seg, t, name in (("a", 0, "Ana"), ("b", 30, "Raj")):
        w.born(seg, t, "living", "outside")
        w.look(seg, name)
    return w


def test_home_described_wrong():
    refuses(dict(HOUSE, people=["Ana", "Ana"]), "name of their own")
    refuses(dict(HOUSE, people=["?x"]), "question mark")
    refuses(dict(HOUSE, rooms={"hall": []}, doors=[]), "at least one room")
    refuses(dict(HOUSE, doors=[["living", "attic"]]), "attic")
    refuses(dict(HOUSE, doors=[["living", "outside"]]), "no way from outside")
    refuses(dict(HOUSE, rooms=dict(HOUSE["rooms"], living=["sonar"])), "camera, a radar")
    refuses(dict(HOUSE, details={}), "has a radar")


def test_the_camera_gives_the_radar_a_name():
    w = couple()
    w.gone("a", 100, "hall")
    w.born("r", 104, "bath", "hall")
    assert w.name("r") == "Ana", w.chances("r")
    assert max(w.where("Ana"), key=w.where("Ana").get) == "bath"


def test_nobody_is_in_two_places():
    w = couple()
    w.gone("a", 100, "hall")
    w.born("r", 104, "bath", "hall")
    w.gone("b", 200, "hall")
    w.born("s", 204, "bed", "hall")
    assert (w.name("r"), w.name("s")) == ("Ana", "Raj")


def test_a_later_look_names_the_earlier_visit():
    w = couple()
    w.gone("a", 100, "hall")
    w.gone("b", 101, "hall")                           # both leave at once: who went where?
    w.born("r", 106, "bath", "hall")
    w.born("s", 107, "bed", "hall")
    assert w.name("r") is None and w.name("s") is None
    w.gone("r", 400, "hall")
    w.born("c", 404, "living", "hall")
    w.look("c", "Raj")
    w.gone("s", 500, "hall")
    w.born("d", 504, "living", "hall")
    w.look("d", "Ana")
    w.tick(1e6)
    got = {seg: name for seg, _, _, _, name, _ in w.settled}
    assert got["r"] == "Raj" and got["s"] == "Ana", got


def test_passing_close_costs_the_name_until_a_look():
    w = Who(Home(dict(HOUSE, rooms=dict(HOUSE["rooms"], living=["camera", "radar"]))))
    for seg, t, name in (("a", 0, "Ana"), ("b", 30, "Raj")):
        w.born(seg, t, "living", "outside")
        w.look(seg, name)
    assert w.name("a") == "Ana"
    w.close("a", "b", 60)
    assert w.name("a") is None, "two people stood close: the sensor may have swapped them"
    w.look("a", "Raj")
    w.look("b", "Ana")
    assert w.name("a") == "Raj" and w.name("b") == "Ana", w.chances("a")


def test_the_hundredth_look_is_not_a_hundred_looks():
    w = Who(Home(HOUSE))
    w.born("a", 0, "living", "outside")
    for _ in range(100):
        w.look("a", "Ana")
    once = Who(Home(HOUSE))
    once.born("a", 0, "living", "outside")
    once.look("a", "Ana")
    assert abs(w.chances("a")["Ana"] - once.chances("a")["Ana"]) < 1e-9


def test_radar_only():
    w = Who(Home(dict(ALONE, rooms=dict(HOUSE["rooms"], living=["radar"]))))
    w.born("a", 0, "living", "hall")
    w.gone("a", 600, "hall")
    w.born("b", 604, "bath", "hall")
    assert w.name("b") == "Ana", "one resident, nobody else about: the radar knows who it is"
    w.born("v", 700, "living", "outside")              # while Ana is in the bathroom somebody else comes in
    assert w.name("v") is None and w.name("b") == "Ana"
    two = Who(Home(dict(HOUSE, rooms=dict(HOUSE["rooms"], living=["radar"]))))
    two.born("a", 0, "living", "hall")
    assert two.name("a") is None, "radars alone cannot tell a couple apart"


def test_back_after_a_day_out():
    w = Who(Home(dict(ALONE, rooms=dict(HOUSE["rooms"], living=["radar"]))))
    w.born("a", 0, "living", "hall")
    w.gone("a", 600, "outside")
    w.born("b", 12 * 3600, "living", "outside")
    w.moved("b")
    assert w.name("b") == "Ana", w.chances("b")


def test_a_reflection_is_not_a_visitor():
    w = Who(Home(ALONE))
    w.born("a", 0, "living", "outside")
    w.look("a", "Ana")
    w.born("ghost", 50, "bath")
    assert w.name("ghost") is None
    w.gone("ghost", 70)
    w.gone("a", 500, "hall")
    w.born("b", 504, "bath", "hall")
    assert w.name("b") == "Ana", w.chances("b")


def test_who_says_what_it_will_not_do():
    w = couple()
    for bad in (lambda: w.look("a", "Nobody"), lambda: w.born("a", 1, "living"), lambda: w.born("z", 1, "hall"), lambda: w.habit("a", "Zed")):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("accepted nonsense")


def test_one_sure_sensor_is_enough():
    for sensor in ("camera", "radar"):
        j = Judge()
        assert [d["do"] for d in j.report(10, "bath", sensor, SURE, "a")] == ["alert"]
        assert [d["do"] for d in j.report(12, "bath", "radar" if sensor == "camera" else "camera", MAYBE, "a")] == ["confirmed"]
        assert j.report(14, "bath", sensor, SURE, "a") == [], "one fall, one alert"
        assert [d["do"] for d in j.report(100, "bath", sensor, SURE, "a")] == ["alert"], "a minute later it may be another fall"


def test_nobody_can_wave_a_sure_fall_away():
    j = Judge()
    for t in range(9):
        j.upright(t, "bath", "a")                      # the other sensor says they are standing
    assert j.report(9, "bath", "radar", SURE, "a")[0]["do"] == "alert"


def test_two_doubts_make_an_alert():
    j = Judge()
    assert j.report(10, "living", "radar", MAYBE, "a") == []
    assert j.report(15, "living", "camera", MAYBE, "a")[0]["do"] == "alert"


def test_a_doubt_nobody_got_up_from():
    j, out = Judge(), []
    j.report(10, "bath", "radar", MAYBE, "a")
    for t in range(11, 90):
        out += j.tick(t)
        j.upright(t, "bath", "helper")                 # somebody else is standing there: says nothing about a
    assert len(out) == 1 and out[0]["do"] == "alert" and 69 <= out[0]["t"] <= 71, out


def test_a_doubt_they_got_up_from():
    j, out = Judge(), []
    j.report(10, "bath", "radar", MAYBE, "a")
    for t in range(11, 200):
        if 20 <= t <= 30:
            j.upright(t, "bath", "a")
        out += j.tick(t)
    assert out == [], out
    assert j.report(201, "bath", "radar", SURE, "a")[0]["do"] == "alert"


def test_up_again_after_an_alert_is_told():
    j = Judge()
    j.report(10, "bath", "radar", SURE, "a")
    out = []
    for t in range(12, 30):
        j.upright(t, "bath", "a")
        out += j.tick(t)
    assert [d["do"] for d in out] == ["got_up"]


def test_lines_up_by_itself():
    got = [sim_line_up.one((s, 10, 0.4, 1.5, 0.15, False)) for s in (21, 22, 23)]
    assert all(g[0] is not None and g[0] < 0.35 and g[1] == 1.5 for g in got), got
    assert sim_line_up.one((21, 5, 0.4, 1.5, 0.15, True))[0] is None, "one straight line cannot fix a floor"
    assert line_up([], [])[0] is None
    rnd = random.Random(1)
    cam = [(i * 0.2, rnd.random(), rnd.random()) for i in range(1500)]
    rad = [(i * 0.1, rnd.uniform(0, 4), rnd.uniform(0, 4)) for i in range(3000)]
    assert line_up(cam, rad)[0] is None, "two sensors that see different things must not be lined up"


def test_line_up_knows_where_it_ends():
    fit = {"h": [1, 0, 0, 0, 1, 0, 0, 0], "box": [-0.2, -0.5, 0.2, 0]}
    assert where(fit, 0.5, 0.9) is not None and where(fit, 0.5, 0.1) is None


def test_breaths():
    for seed in range(4):
        rnd = random.Random(seed)
        got, why = breath.rate(breath.chest(sim_breath.echo(rnd, 15, 4, 0.05, uneven=0.03)), 20)
        assert got is not None and abs(got - 15) < 1.5, (got, why)


def test_no_breaths_rather_than_wrong_ones():
    rnd = random.Random(3)
    n = breath.WINDOW_S * 20
    assert breath.rate([rnd.gauss(0, 0.01) for _ in range(n)], 20) == (None, "nobody breathing in view")
    assert breath.rate([0.0] * 50, 20)[1] == "not enough signal"
    assert breath.rate([math.nan] * n, 20)[1] == "broken signal"
    turning = [2 * math.sin(2 * math.pi * 0.25 * i / 20) + (30 if i > n / 2 else 0) for i in range(n)]
    assert breath.rate(turning, 20) == (None, "moving")
    two = [2 * math.sin(2 * math.pi * 12 / 60 * i / 20) + 1.9 * math.sin(2 * math.pi * 21 / 60 * i / 20) for i in range(n)]
    assert breath.rate(two, 20)[0] is None
    assert breath.night([(15.0, None)] * 10) is None and breath.night([(15.0, None)] * 40 + [(None, "moving")] * 40)["rate"] == 15.0


def days_of(n, **more):
    rnd = random.Random(5)
    return [{"sources": {"living camera": {"covered": 1.0, "named": 1.0, "pace": round(0.9 + rnd.uniform(-0.03, 0.03), 3)},
                         "bed radar": {"covered": 1.0, "named": 1.0, "pace": round(0.8 + rnd.uniform(-0.03, 0.03), 3)},
                         "bath radar": {"covered": 1.0, "named": 1.0, "toilet_visits": 6 + rnd.randrange(2)}}} for _ in range(n)]


def state(days, key):
    return next(x for x in U.compare(days) if x["key"] == key)["state"]


def test_usual_learns_then_notices():
    d = days_of(30)
    assert state(d[:4], "pace") == "learning" and state(d, "pace") == "usual"
    for x in d[-7:]:
        for s in ("living camera", "bed radar"):
            x["sources"][s]["pace"] = round(x["sources"][s]["pace"] - 0.15, 3)
    assert state(d, "pace") == "change"
    d = days_of(30)
    d[-1]["sources"]["bath radar"]["toilet_visits"] = 14
    assert state(d, "toilet_visits") == "unusual"


def test_a_new_sensor_is_not_an_illness():
    d = days_of(40)
    for x in d[20:]:                                   # the camera is replaced by one that reads 20% lower, under a new name
        p = x["sources"].pop("living camera")
        x["sources"]["living camera 2"] = dict(p, pace=round(p["pace"] * 0.8, 3))
    assert all(state(d[:n], "pace") == "usual" for n in range(21, 41))


def test_a_blind_sensor_is_not_an_empty_bathroom():
    d = days_of(30)
    d[-1]["sources"].pop("bath radar")
    assert state(d, "toilet_visits") == "unknown"
    d[-1]["sources"]["bath radar"] = {"covered": 1.0, "named": 0.5, "toilet_visits": 2}
    assert state(d, "toilet_visits") == "unknown", "half of the time there was 'someone'"
    assert not any(x["key"] == "breaths" for x in U.compare(d)), "nothing measures it: nothing is said"


def test_whole_home_both():
    mark, out, b, t0 = sim_home.play("both", ["Ana", "Raj"], 1.5, 11, True)
    assert not b.errors, b.errors
    assert b.fell and [d["do"] for d in out if d["room"] == "bath"] == ["alert"], out
    assert sum(m["wrong"] for m in mark.values()) <= 0.05 * sum(sum(m.values()) for m in mark.values()), mark
    day = b.person_days("Ana")[0]["sources"]
    assert day["bath radar"]["named"] <= 1 and "pace" in day["living radar"] and day["living radar"]["bed_h"] is None


def test_whole_home_radar_only():
    mark, out, b, t0 = sim_home.play("radar", ["Ana"], 1.2, 12, True)
    assert not b.errors, b.errors
    assert all(m["right"] >= 0.9 * sum(m.values()) for m in mark.values()), mark
    assert [(d["do"], d["room"]) for d in out] == [("alert", "bath")], out


def test_whole_home_camera_only():
    mark, out, b, t0 = sim_home.play("camera", ["Ana"], 1.0, 13)
    assert not b.errors and mark["living"]["right"] > 0.9 * sum(mark["living"].values()), (mark, b.errors)


def bath_brain(**more):
    conf = sim_home.conf("radar", ["Ana"])
    b = B.Brain(conf, beside=False)
    rnd = random.Random(7)

    def stand(t, x, y, h, s):
        out = []
        for i in range(int(s * 10)):
            t += 0.1
            b.radar("bath", t, [] if h is None else [(1, x + rnd.gauss(0, 0.05), y + rnd.gauss(0, 0.05), h)])
            if i % 10 == 0:
                out += b.decisions(t)
        return t, out
    return b, stand


def test_sides_of_the_bed():
    conf = sim_home.conf("radar", ["Ana", "Raj"])
    refuses(dict(conf, details=dict(conf["details"], bath=dict(conf["details"]["bath"], sides={"Zed": [0, 0, 1, 1]}))), "side of the bed")
    conf["details"]["bedroom"]["sides"] = {"Ana": [1.6, 0, 2.8, 1.9], "Raj": [2.8, 0, 4.0, 1.9]}
    b = B.Brain(conf, beside=False)
    for i in range(3000):
        t = T0 + i / 10
        b.radar("bedroom", t, [(1, 2.2 + 0.1 * math.sin(i / 9), 1.0, 0.6), (2, 3.5 + 0.1 * math.sin(i / 7), 1.0, 0.6)])
        if i % 10 == 0:
            b.decisions(t)
    best = [max(b.who.chances(x.id).items(), key=lambda c: c[1]) for x in sorted(b.rooms["bedroom"].bodies, key=lambda x: x.xy[0])]
    assert not b.errors and [n for n, _ in best] == ["Ana", "Raj"] and all(0.9 < c for _, c in best), (best, b.errors)


def test_falling_in_the_doorway_is_not_leaving():
    b, stand = bath_brain()
    t, _ = stand(T0, 0.4, 0.4, 1.1, 3)
    t, _ = stand(t, 0.5, 0.5, 0.2, 8)
    t, out = stand(t, 0, 0, None, 200)                 # lies still and fades from the radar's view
    assert [d["do"] for d in out] == ["alert"], out


def test_one_reflection_does_not_stand_them_up():
    b, stand = bath_brain()
    t, _ = stand(T0, 0.4, 0.4, 1.1, 2)
    t, _ = stand(t, 1.2, 1.2, 1.1, 2)
    t, _ = stand(t, 1.3, 1.3, 0.2, 8)
    b.radar("bath", t + 1.0, [(9, 1.6, 1.5, 1.2)])     # a single dot at standing height
    t, out = stand(t + 1.1, 0, 0, None, 200)
    assert [d["do"] for d in out] == ["alert"], out


def test_half_way_up_for_a_moment_is_not_getting_up():
    def last_seen(high):
        b, stand = bath_brain()
        t, _ = stand(T0, 0.4, 0.4, 1.1, 2)
        t, _ = stand(t, 1.3, 1.3, 0.35, 12)
        t, _ = stand(t, 1.3, 1.3, 0.75, high)          # the last readings before they fade
        return [d["do"] for d in stand(t, 0, 0, None, 200)[1]]
    assert last_seen(0.6) == ["alert"], "a few stray readings"
    assert last_seen(5) == [], "sat up on the edge of the tub"


def test_somebody_standing_beside_does_not_hide_the_fall():
    for helper_from in (-20, 40):                      # was there all along / comes in through the door afterwards, past the fallen person
        b, _ = bath_brain()
        rnd, out = random.Random(4), []
        for i in range(-250, 2500):
            t, s = T0 + 100 + i / 10, i / 10
            dots = []
            if s < 25:
                dots.append((1, 0.45, 0.45, 1.1 if s < 0 else 0.2))
            if s > helper_from and int(s) % 40 < 25:   # stands still, so fades and comes back again and again
                far = min(1.0, max(0.0, (s - helper_from) / 3)) if helper_from > 0 else 1.0
                dots.append((2, 0.4 + 0.5 * far, 0.3 + 1.3 * far, 1.1))
            b.radar("bath", t, [(n,) + tuple(v + rnd.gauss(0, 0.06) for v in xyz) for n, *xyz in dots])
            if i % 10 == 0:
                out += b.decisions(t)
        assert [d["do"] for d in out][:1] == ["alert"], (helper_from, out)


def test_one_camera_track_has_one_vote():
    """The camera is wrong about one person and stays wrong. Passing somebody close by must not turn that into more proof."""
    def home():
        w = Who(Home(dict(HOUSE, rooms=dict(HOUSE["rooms"], living=["camera", "radar"]))))
        for seg, t in (("a", 0), ("b", 30)):
            w.born(seg, t, "living", "outside")
        w.look("a", "Ana", source=1)
        return w
    w = home()
    before = w.chances("a")["Ana"]
    for t in range(100, 1000, 100):
        w.close("a", "b", t, swap=0.0)
        w.look("a", "Ana", source=1)
    assert abs(w.chances("a")["Ana"] - before) < 0.01, (before, w.chances("a"))


def test_a_trip_is_not_a_change_in_health():
    """Found in a real recorded home: eleven empty days were "different", and so were the ordinary weeks afterwards."""
    rnd = random.Random(5)

    def day(out=False):
        part = {"covered": 1.0, "present_h": rnd.uniform(0, 2) if out else rnd.uniform(20, 24), "toilet_visits": 0 if out else rnd.choice([6, 7, 7, 8]),
                "active_min": 0 if out else rnd.gauss(300, 20), "bed_h": None if out else rnd.gauss(8, 0.3)}
        return {"sources": {"home": part}}
    days = [day() for _ in range(20)] + [day(out=True) for _ in range(11)] + [day() for _ in range(25)]
    for d in range(20, len(days)):
        states = {x["key"]: x["state"] for x in U.compare(days[:d + 1])}
        assert (states.get("home") == "away") == (d < 31), (d, states)
        assert not {"change", "unusual"} & set(states.values()), (d, states)
    fewer = days[:20] + [{"sources": {"bedroom": dict(day()["sources"]["home"], present_h=9)}}]
    assert "home" not in {x["key"] for x in U.compare(fewer)}, "another set of sensors is not a trip"
    more = days + [{"sources": {"home": dict(day()["sources"]["home"], toilet_visits=12)}} for _ in range(7)]
    assert {x["key"]: x["state"] for x in U.compare(more)}["toilet_visits"] == "change", "a real change is still seen after the trip"


def test_naming_breaks_and_the_fall_still_goes_out():
    b, stand = bath_brain()
    b.who.born = b.who.tick = lambda *a, **k: 1 / 0
    t, _ = stand(T0, 0.4, 0.4, 1.1, 12)
    assert b.errors and b.lost_names, "the mistake is kept to be looked at"
    b.who.name = lambda *a: 1 / 0
    b.fall("bath", "radar", t, SURE)
    out = b.decisions(t)
    assert [(d["do"], d["name"]) for d in out] == [("alert", None)], out
    assert "Someone may have fallen in the bath" in B.sentence(out[0])


def test_a_silent_sensor_lets_go():
    b, stand = bath_brain()
    t, _ = stand(T0, 1.2, 1.2, 1.1, 10)
    assert b.rooms["bath"].bodies
    for s in range(30):
        b.decisions(t + s)
    assert not b.rooms["bath"].bodies, "unplugged radar: nobody is known to be there any more"
    t, _ = stand(t + 60, 1.2, 1.2, 1.1, 5)
    assert b.rooms["bath"].bodies and not b.errors


def test_odd_input():
    b, stand = bath_brain()
    b.radar("bath", T0, [(1, math.nan, 1, 1), (2, 1e9, 1, 1)])
    b.radar("bath", T0 - 1, [])
    t, _ = stand(T0 - 86400, 1.2, 1.2, 1.1, 5)         # the clock was set back a day
    assert b.rooms["bath"].bodies and not b.errors
    c = B.Brain(sim_home.conf("camera", ["Ana"]), beside=False)
    for i in range(40):
        c.camera("living", T0 + i / 2, [{"id": 1, "name": "Somebody Else", "spot": None}, {"id": None}])
        c.decisions(T0 + i / 2)
    assert not c.errors and len(c.rooms["living"].bodies) == 1


def test_commands():
    with tempfile.TemporaryDirectory() as d:
        good, bad = os.path.join(d, "home.json"), os.path.join(d, "bad.json")
        with open(good, "w") as f:
            json.dump(sim_home.conf("both", ["Ana", "Raj"]), f)
        with open(bad, "w") as f:
            f.write("{")
        run = [sys.executable, os.path.join(HERE, "..", "relay", "home", "brain.py"), "check"]
        ok = subprocess.run(run + [good], capture_output=True, text=True)
        assert ok.returncode == 0 and "No camera sees the doors of: bedroom, bath" in ok.stdout, ok
        no = subprocess.run(run + [bad], capture_output=True, text=True)
        assert no.returncode == 1 and "not valid JSON" in no.stdout and "Traceback" not in no.stderr, no


if __name__ == "__main__":
    for name, test in sorted(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok ", name)
