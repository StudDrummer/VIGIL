"""ROOM_RADAR_V1: the ceiling radar for one room, against a pretend sensor that speaks the LD6004's real message format.
These prove the software does what is written down. They say nothing about how well a real radar sees people."""
import io
import json
import math
import os
import pty
import random
import struct
import sys
import tempfile
import threading
import time
import tty
from contextlib import redirect_stdout

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "relay", "radar"))
import room_radar as rr  # noqa: E402

ROOM = rr.Room(rr.DEMO)
DOOR, UP = (4.2, 3.4), 1.1


def play(script, room=ROOM, **more):
    return rr.play(room, rr.PretendRoom(room, script, **more).messages())


def kinds(events, what):
    return [e for e in events if e["what"] == what]


def run(*argv):
    out = io.StringIO()
    with redirect_stdout(out):
        code = rr.main(list(argv))
    return code, out.getvalue()


def test_frames_match_the_protocol():
    # worked by hand from the manual: 01, id 8001, length 4, type 0201, NOT xor, command 08 little-endian, NOT xor
    head = bytes([0x01, 0x80, 0x01, 0x00, 0x04, 0x02, 0x01])
    x = 0x01 ^ 0x80 ^ 0x01 ^ 0x04 ^ 0x02 ^ 0x01
    assert rr.control(0x08, 0x8001) == head + bytes([~x & 0xFF, 8, 0, 0, 0, ~8 & 0xFF])
    assert len(rr.frame(rr.T_VERSION)) == 8                    # a question without data has no second check


def test_parser_never_loses_a_good_message():
    rng = random.Random(3)
    good = [rr.frame(rr.T_TARGETS, struct.pack("<Ifffii", 1, i * 0.1, -0.5, 1.2, 0, i), i) for i in range(200)]
    noise = b"".join(bytes([rng.choice([1, 1, rng.randrange(256)]) for _ in range(rng.randrange(6))]) + g for g in good)
    p, got = rr.Parser(), []
    while noise:
        n = rng.randrange(1, 40)
        got += p.feed(noise[:n])
        noise = noise[n:]
    assert [rr.targets(b)[0][0] for k, b in got if k == rr.T_TARGETS] == list(range(200))
    broken = bytearray(good[5])
    broken[15] ^= 0x40
    p = rr.Parser()
    assert [rr.targets(b)[0][0] for _, b in p.feed(bytes(broken) + good[6])] == [6] and p.bad == 1


def test_bad_numbers_are_kept_out():
    one = lambda x: struct.pack("<Ifffii", 1, x, 0, 1, 0, 0)
    assert rr.targets(one(float("nan"))) == [] and rr.targets(one(1e9)) == []
    assert rr.targets(one(1.0)[:-1]) is None and rr.targets(b"") is None and rr.targets(struct.pack("<I", 0)) == []


def test_a_morning():
    events, totals, _ = play(rr.DEMO_SCRIPT)
    assert [e["zone"] for e in kinds(events, "visit")] == ["Bed", "Chair"]
    assert len(kinds(events, "leave")) == 2 and len(kinds(events, "enter")) == 3
    falls = kinds(events, "possible_fall")
    assert len(falls) == 1 and falls[0]["quick"] and falls[0]["alone"]
    assert totals["alone"] < totals["present"] < totals["covered"]


def test_pace_is_right_and_only_kept_when_alone():
    for true in (0.4, 0.8, 1.2):
        d = math.dist((0.5, 3.3), (4.1, 3.3))
        events, _, _ = play([(3, {1: (0.5, 3.3, UP)}), (d / true, {1: (4.1, 3.3, UP)}), (4, {1: (4.1, 3.3, UP)})])
        walks = kinds(events, "walk")
        assert len(walks) == 1 and walks[0]["alone"] and abs(walks[0]["pace"] - true) < 0.1 * true, (true, walks)
        both, _, _ = play([(3, {1: (0.5, 3.3, UP), 2: (1, 1, 0.6)}), (d / true, {1: (4.1, 3.3, UP), 2: (1, 1, 0.6)}), (4, {1: (4.1, 3.3, UP), 2: (1, 1, 0.6)})])
        assert all(not w["alone"] for w in kinds(both, "walk")) and kinds(both, "walk")


def test_a_still_person_is_not_gone_and_keeps_their_number():
    chair = (4.1, 0.5, 0.75)
    events, totals, _ = play([(1, {1: DOOR + (UP,)}), (3, {1: chair}), (600, {1: chair}), (3, {1: (2.4, 2.0, UP)})], fade_s=20)
    assert [e["what"] for e in events if e["what"] in ("enter", "leave", "lost")] == ["enter"], events
    assert totals["present"] > 600


def test_a_fall_that_fades_from_view_still_counts():
    down = (1.3, 2.9, 0.2)
    events, _, _ = play([(3, {1: (3, 2.5, UP)}), (2, {1: (1.5, 2.8, UP)}), (0.8, {1: down}), (60, {1: down})], fade_s=3)
    falls = kinds(events, "possible_fall")
    assert len(falls) == 1 and falls[0]["faded"] and falls[0]["quick"]


def test_what_is_not_a_fall():
    for script in ([(3, {1: (2.2, 1.9, UP)}), (2, {1: (1, 0.8, 0.5)}), (200, {1: (1, 0.8, 0.5)})],                      # lies down in bed
                   [(3, {1: (3, 2.5, UP)}), (1, {1: (3, 2.5, 0.4)}), (8, {1: (3, 2.5, 0.4)}), (1, {1: (3, 2.5, UP)}), (60, {1: (3, 2.5, UP)})],   # picks something up
                   [(3, {1: (4.1, 1.5, UP)}), (2, {1: (4.1, 0.5, 0.75)}), (200, {1: (4.1, 0.5, 0.75)})]):                 # sits down
        assert not kinds(play(script)[0], "possible_fall"), script


def test_slowly_ending_up_on_the_floor_is_found_too():
    events, _, _ = play([(3, {1: (3, 2.5, UP)}), (20, {1: (3, 2.5, 0.75)}), (15, {1: (3, 2.5, 0.75)}), (5, {1: (3, 2.5, 0.25)}), (150, {1: (3, 2.5, 0.25)})])
    falls = kinds(events, "possible_fall")
    assert len(falls) == 1 and not falls[0]["quick"]


def test_reflections_and_the_next_room_are_not_people():
    t, tr = 0.0, rr.Tracker(ROOM)
    for i in range(300):
        t += 0.1
        dots = [(9, 2.0, 2.0, 1.0)] if i % 40 < 3 else []      # blinks for 0.3 s now and then
        assert not tr.update(t, dots + [(8, 7.0, 2.0, 1.0)])   # somebody behind the wall, all the time
    assert not tr.people()


def test_rising_from_bed_at_night_is_one_exit():
    bed, edge = (1, 0.8, 0.5), (1.9, 1.5, 0.9)
    events, _, _ = play([(3, {1: bed}), (60, {1: bed}), (1, {1: edge}), (5, {1: edge}), (3, {1: (3, 2.5, UP)}), (15, {1: (3.2, 2.5, UP)}),
                         (3, {1: bed}), (40, {1: bed})], fade_s=10)
    assert len(kinds(events, "visit")) == 2, events


def days(n, **more):
    return [dict({"covered": 1.0, "pace": 0.8 + 0.02 * ((i * 7) % 3 - 1), "active_min": 200, "walks": 30, "bed_h": 8, "night_bed_exits": 1,
                  "toilet_visits": 6}, **more) for i in range(n)]


def state(ds, key="pace"):
    return next(c["state"] for c in rr.compare(ds) if c["key"] == key)


def test_the_rooms_own_usual():
    assert state(days(6)) == "learning" and state(days(8)) == "usual"
    slow = days(1, pace=0.6)
    assert state(days(10) + slow) == "unusual" and state(days(10) + slow * 3) == "change"
    assert state(days(10) + slow * 2 + days(1)) == "usual"
    assert state(days(10) + days(1, pace=0.75)) == "usual"     # 0.05 m/s is inside what the sensor can be wrong by
    assert state(days(10) + days(1, pace=0.6, covered=0.5)) == "unknown" and state(days(10) + days(1, pace=None)) == "unknown"
    assert state(days(10, covered=0.3) + days(1)) == "learning"  # days with holes teach it nothing


def test_ordinary_days_stay_quiet_and_a_slower_walk_is_found():
    rng = random.Random(5)
    day = lambda mid: {"covered": 1, "pace": rng.gauss(mid, 0.04)}
    flagged = sum(state([day(0.8) for _ in range(33)]) != "usual" for _ in range(1000))
    assert flagged < 20, flagged                               # under 2 in 100 ordinary days
    found = 0
    for _ in range(200):
        ds = [day(0.8) for _ in range(30)]
        hit = False
        for _ in range(14):
            ds.append(day(0.7))
            hit = hit or state(ds) == "change"
        found += hit
    assert found > 180, found                                  # 0.1 m/s slower is called a change within two weeks


def test_which_way_is_down_and_round():
    rng = random.Random(1)
    noisy = lambda *v: [tuple(x + rng.gauss(0, 0.1) for x in v) for _ in range(50)]
    assert rr.down_axis(noisy(0, 0, 1.2), 2.44) == "z" and rr.down_axis(noisy(0, 1.2, 0), 2.44) == "y"
    assert rr.down_axis(noisy(0, 1.2, 1.1), 2.44) is None
    for down in "yz":
        for turn in (0, 90, -135):
            for mirror in (False, True):
                room = rr.Room(dict(rr.DEMO, down=down, turn=turn, mirror=mirror))
                real, pairs = [], []
                for x, f in ((1.2, 0.3), (-0.4, 1.5)):
                    rx, ry, h = room.place(*((x, 1.0, f) if down == "y" else (x, f, 1.0)))
                    assert abs(h - 1.44) < 1e-9
                    pairs.append(((x, f), (rx - room.radar[0], ry - room.radar[1])))
                got = rr.fit_turn(pairs)
                assert got and abs(got[0] - turn) < 0.2 and got[1] is mirror and got[2] < 0.01, (down, turn, mirror, got)
    assert rr.fit_turn([((1, 0), (1, 0)), ((-1, 0), (-1, 0))]) is None


class Sensor:
    """A serial port with a pretend LD6004 on the other end."""
    def __init__(self, dots):
        self.m, s = pty.openpty()
        tty.setraw(s)
        self.path, self.dots, self.on, self.heard = os.ttyname(s), dots, True, b""
        threading.Thread(target=self.talk, daemon=True).start()
        threading.Thread(target=self.hear, daemon=True).start()

    def talk(self):
        n = 0
        while self.on:
            n += 1
            os.write(self.m, rr.frame(rr.T_TARGETS, struct.pack("<I", len(self.dots)) + b"".join(
                struct.pack("<fffii", *d, 0, i) for i, d in enumerate(self.dots)), n))
            time.sleep(0.02)

    def hear(self):
        while self.on:
            self.heard += os.read(self.m, 100)
            if rr.control(rr.C_INSTALL_ASK, 0x8003) in self.heard:
                self.heard = b""
                os.write(self.m, rr.frame(rr.T_INSTALL, struct.pack("<I", 0)))


def test_commands_from_start_to_report():
    rr.GAP_S = 0.01
    where = os.environ["VIGIL_ROOM_DIR"] = tempfile.mkdtemp()
    s = Sensor([(0.0, 0.0, 1.2)])
    assert run("watch", "--port", s.path)[0] == 1                                 # no room yet
    assert run("room", "--size", "4x3", "--at", "5,1", "--mount", "244")[0] == 1    # the radar outside the room
    assert run("room", "--size", "4x3", "--at", "2,1.5", "--mount", "244", "--name", "Mom's \U0001F6CF <room>")[0] == 0
    assert run("zone", "bed", "0,0,9,1")[0] == 1 and run("zone", "bed", "1,a,2,3")[0] == 1
    assert run("zone", "bed", "0,0,1,1")[0] == 0 and run("zone", "door", "3.4,1,4,2")[0] == 0
    code, out = run("check", "--port", s.path, "--seconds", "1")
    assert code == 0 and "Ceiling mode: on" in out and "Damaged messages: 0" in out, out
    code, out = run("run", "--port", s.path, "--seconds", "1")
    assert code == 1 and "axes" in out                                             # heights would be a guess
    spots = iter([(0.0, 0.0, 1.2), (-1.5, -1.0, 1.7), (1.7, 0.0, 1.3)])            # under it, the bed, the door
    rr.input = lambda q: setattr(s, "dots", [next(spots)])
    code, out = run("axes", "--port", s.path, "--seconds", "0.8")
    assert code == 0 and "z axis points down, it is turned 0 degrees, and" in out.replace("-0", "0"), out
    code, out = run("run", "--port", s.path, "--seconds", "2")
    assert code == 0 and any(f.startswith("totals-") for f in os.listdir(where))
    assert rr.read_lines(os.path.join(where, "events.jsonl"))[0]["what"] == "enter"
    assert run("report")[0] == 1                                                   # today is not over
    for i in range(1, 12):
        day = time.strftime("%Y-%m-%d", time.localtime(time.time() - i * 86400))
        rr.save_json(os.path.join(where, "totals-%s.json" % day), {"covered": 86000, "present": 30000, "alone": 30000, "active": 9000})
    code, out = run("report")
    page = open(os.path.join(where, "report.html")).read()
    assert code == 0 and "Time moving: 150 min, usually 150" in out and "Walking pace: still learning, 0 of 7 days" in out, out
    assert "<room>" not in page and "&lt;room&gt;" in page
    s.on = False


def test_a_dead_sensor_is_not_an_empty_room():
    class Silent:
        def read(self, _):
            time.sleep(0.01)
            return b""
    try:
        list(rr.listen(Silent(), quiet_s=0.1))
        assert False
    except rr.RadarError as e:
        assert "said nothing" in str(e)


def test_it_cannot_alert_anyone():
    src = open(rr.__file__).read()
    for word in ("urllib", "requests", "socket", "http.client", "/sensor", "subprocess"):
        assert word not in src, word


if __name__ == "__main__":
    for name, f in sorted(globals().items()):
        if name.startswith("test_") and callable(f):
            f()
            print("ok ", name, flush=True)
