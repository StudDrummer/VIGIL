"""CONFIRM_TEST_V1 and ROOM_STATES_V1: the plans are the ones written down before the data, a person is never called a dummy, every
trial is recorded for the same time, and LOW_SHARE_V1 is applied exactly as it was written."""
import os

import test_radar as T

vr, radar_sim, run, TMP = T.vr, T.radar_sim, T.run, T.TMP
import radar_charts as rc  # noqa: E402

vr.TICK_S = 0.05


def plan(*flags):
    a = vr.parser().parse_args(["test", "--place", "x", "--height", "225"] + list(flags))
    return vr.make_plan(a)


def test_plans():
    p = plan("--water", "off", "--confirm")
    kinds = [t["kind"] for t in p]
    assert (kinds.count("mat"), kinds.count("move"), kinds.count("lie"), kinds.count("empty"), kinds.count("drop")) == (10, 10, 2, 1, 0), kinds
    assert {t["seconds"] for t in p if t["kind"] != "empty"} == {30}
    assert [t["n"] for t in p] == list(range(1, 24)) and len({t["spot"] for t in p if t.get("spot")}) == 2
    for way in ("forward", "left", "right"):
        assert 3 <= sum(t["what"].endswith(way) for t in p) <= 4, way
    for what in vr.LOOKALIKES.values():
        assert sum(t["what"] == what for t in p) == 2, what
    assert not any("dummy" in t["what"] for t in p)
    dry, wet = plan("--water", "off", "--room-check"), plan("--water", "on", "--room-check")
    assert [t["what"] for t in dry if t["kind"] == "empty"] == ["quiet: fan off, no water", "fan on", "toilet flushed"]
    assert [t["what"] for t in wet if t["kind"] == "empty"] == ["shower on"]
    assert [t["what"] for t in dry if t["kind"] == "move"] == [t["what"] for t in wet if t["kind"] == "move"]
    assert {t["kind"] for t in dry + wet} == {"empty", "move"}                             # nobody falls in a bathroom


def test_the_rule_is_not_changed():
    row = lambda s, *h: {"s": s, "heights": list(h) or None}
    assert rc.low_share([row(1, 10, 85, 15, 0, 0)]) == 1
    assert rc.low_share([row(1, 9, 100, 0, 0, 0), row(2, 400, 84, 16, 0, 0), row(3)]) is None
    fell = [row(1, 200, 20, 80, 0, 0), row(4, 150, 95, 5, 0, 0), row(8, 30, 100, 0, 0, 0), row(11, 4, 100, 0, 0, 0)]
    assert rc.low_share(fell) == 4 and rc.faded(fell) == 11 and rc.faded(fell[:3]) is None


def test_refused():
    s = radar_sim.start()
    base = ["test", "--port", s.path, "--place", "no", "--height", "225"]
    for flags, why in ((["--water", "on", "--confirm"], "only for a dry room"), (["--water", "off", "--confirm", "--quick"], "tests of their own"),
                       (["--water", "off", "--confirm", "--room-check"], "one at a time"), (["--water", "off", "--confirm", "--sensitivity", "2"], "pilot's settings")):
        code, out, _ = run(base + flags)
        assert code == 1 and why in out, out
    s.stop()


def test_new_falls_from_start_to_report():
    s = radar_sim.start()
    old = dict(vr.CONFIRM)
    vr.CONFIRM.update(empty_min=0.01, seconds=1.0, count_s=0, leave_s=0)
    cmd = ["test", "--port", s.path, "--place", "den", "--water", "off", "--height", "225", "--confirm"]
    order = [k for _spot, o in vr.CONFIRM_ORDER for k in o]
    falls = 0
    answers = [lambda: ""]

    def start(k):
        def go():
            nonlocal falls
            s.set(fall=0)
            s.heights = (100, 30, 50, 20, 0)
            if k in ("forward", "left", "right"):
                falls += 1
                T.later(s, 0.3, fall=1 if falls % 2 else 0)                       # the radar's own alarm finds every other one
                s.heights = (60, 90, 10, 0, 0)
            elif k == "lie":
                s.heights = (60, 90, 10, 0, 0)
            return ""
        return go
    for k in order:
        answers += [start(k), ""]
    try:
        code, out, asked = run(cmd, answers[:11])                                   # stopped after the 5th trial, then carried on
        assert "Stopped after 6 of 23" in out, out
        code, out, asked = run(cmd, answers[11:])
    finally:
        vr.CONFIRM.clear(); vr.CONFIRM.update(old)
    assert code == 0 and "6 of 23 done" in out and "All 23 trials done" in out and "could not be made" not in out, out
    assert "dummy" not in out.split("New test")[-1].lower().split("radar tests so far")[0], out
    assert "Lie still until it says DONE" in out and "Stay down 15 seconds" not in out      # one instruction, not two that disagree
    ses = [x for x in rc.load(False) if x.get("design") == "confirm"][-1]
    c = rc.confirm(ses)
    assert (c["mat"]["n"], c["mat"]["radar"], c["mat"]["low"], c["mat"]["either"]) == (10, 5, 10, 10), c
    assert (c["move"]["n"], c["move"]["radar"]) == (10, 0) and c["lie"]["n"] == 2 and c["lie"]["low"] == 2, c
    assert all(t["recorded_s"] >= 1.0 for t in ses["good"] if t["kind"] == "mat")          # found or not, the same time
    assert "LOW_SHARE_V1 (tested unchanged)" in out and "10 of 10 (100%, range 72-100%)" in out, out
    assert "The new tests" in open(os.path.join(TMP, "charts.html")).read()
    assert "one big step to the side" in open(os.path.join(TMP, "all_trials.csv")).read()
    row = [r for r in vr.summarize(False) if r["place"] == "den (new falls)"][0]
    assert (row["drops"], row["mats"], row["mats_detected"], row["moves"]) == (0, 10, 5, 10), row
    s.stop()


def test_room_check():
    s = radar_sim.start()
    states, room = dict(vr.ROOM_STATES), dict(vr.ROOM)
    vr.ROOM_STATES.update({k: tuple((a, 0.6, 0 if c else c, d) for a, b, c, d in v) for k, v in states.items()})
    vr.ROOM.update(move_s=0.4, count_s=0, leave_s=0)
    try:
        for water, n in (("off", 3), ("on", 1)):
            s.heights = (0, 0, 0, 0, 0) if water == "off" else (45, 10, 60, 30, 0)
            code, out, _ = run(["test", "--port", s.path, "--place", "bath", "--water", water, "--height", "240", "--room-check"], [""] * (n + 10))
            assert code == 0 and "All %d trials done" % (n + 5) in out and "nobody falls in this one" in out, out
    finally:
        vr.ROOM_STATES.update(states); vr.ROOM.update(room)
    assert "Empty, shower on" in out and "points  45 (most 45)" in out and "Empty, fan on" in out, out
    s.stop()


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_") and callable(f):
            f()
            print("ok", k)
