"""HEIGHTS_V1, RADAR_CHARTS_V1, ROOM_MAP_V1, PILOT_V1: the height bands are recorded and drawn, a radar without them
still works, and the room map rule does exactly what was written down before the sensor arrived."""
import json
import os
import xml.dom.minidom

import test_radar as T

vr, radar_sim, run, TMP = T.vr, T.radar_sim, T.run, T.TMP
import radar_charts as rc  # noqa: E402

vr.TICK_S = 0.05


def folder(place):
    return os.path.join(TMP, [s for s in vr.sessions(False) if s["place"] == place][-1]["folder"])


def test_height_bands_are_told_from_a_position():
    r = vr.Radar(port=None)
    r._extra(bytes([0, 40, 80, 15, 5, 0]), 1.0)
    assert r.state["heights"] == (40, 80, 15, 5, 0)
    r._extra(bytes([0xFF, 0xF4, 0, 40]), 1.0)               # 4 bytes: x = -12, y = 40
    assert r.state["track"] == (-12, 40) and r.state["heights"][0] == 40
    r._extra(bytes([0, 9, 255, 255, 0, 0]), 2.0)            # shares that cannot be: kept out
    r._extra(b"\x0f", 2.0)                                  # our own question echoed
    assert r.state["heights"] == (40, 80, 15, 5, 0)


def test_recorded_and_drawn():
    s = radar_sim.start()
    s.heights = (33, 70, 20, 10, 0)
    code, out, _ = run(["test", "--port", s.path, "--place", "charts", "--water", "off", "--moves", "1", "--drops", "1"] + T.FAST,
                       ["", "", "", lambda: T.later(s, 0.3, fall=1), ""])
    assert code == 0 and "could not be made" not in out, out
    rows = vr.read_lines(os.path.join(folder("charts"), "series.jsonl"))
    mine = [r for r in rows if r["n"] == 3]
    assert len(mine) >= 5 and any(r["heights"] == [33, 70, 20, 10, 0] for r in mine) and mine[-1]["fall"] == 1, mine[-3:]
    assert json.load(open(os.path.join(TMP, "summary.json")))["height_bands"] is True
    for n in ("rates", "drops", "empty"):
        xml.dom.minidom.parse(os.path.join(TMP, "chart-%s.svg" % n))
    page = open(os.path.join(TMP, "charts.html")).read()
    assert page.count("<svg") == 3 and "found after" in page and "SIMULATED" not in page
    s.stop()


def test_a_radar_without_height_bands_still_works():
    s = radar_sim.start()
    s.offers = False
    old = vr.Radar.ask
    vr.Radar.ask = lambda self, c, k, data=b"\x0f", tries=3, wait=1.0: old(self, c, k, data, tries, min(wait, 0.15))
    try:
        code, out, _ = run(["check", "--port", s.path, "--height", "244", "--seconds", "2"])
        assert code == 0 and "gives no height bands" in out and "readings arrive" in out, out
        code, out, _ = run(["test", "--port", s.path, "--place", "plain", "--water", "off", "--moves", "1", "--drops", "1"] + T.FAST,
                           ["", "", "", "", ""])
        assert code == 0 and "All 3 trials done" in out and "could not be made" not in out, out
    finally:
        vr.Radar.ask = old
    s.stop()


def test_check_says_what_the_radar_offers():
    s = radar_sim.start()
    s.heights = (10, 50, 50, 0, 0)
    code, out, _ = run(["check", "--port", s.path, "--height", "300", "--seconds", "2"])
    assert code == 0 and "height bands arrive" in out and "itself measures 231 cm, you said 300" in out, out
    s.stop()


def fake(place, water, empty_low, moves, drops):
    """A finished session on the card with chosen low points: (empty level), one number per trial."""
    d = os.path.join(TMP, "2026-12-29_%s_%s" % (place, water))
    os.makedirs(d)
    trials = [("empty", empty_low)] + [("move", v) for v in moves] + [("drop", v) for v in drops]
    vr.save_json(os.path.join(d, "session.json"), {"place": place, "water": water, "simulated": False, "done": True, "plan": [],
                                                   "settings_wanted": {"height_cm": 244, "fall_s": 5, "sensitivity": 3}})
    for n, (kind, v) in enumerate(trials, 1):
        vr.append(os.path.join(d, "trials.jsonl"), {"n": n, "kind": kind, "what": kind, "at": "t%d" % n, "seconds": 45, "alarms": 0, "first_alarm_s": None,
                                                    "person_seen": 0, "ok": True}, sync=False)
        for i in range(90):
            x = v + (i % 2) * 2 - 1 if kind == "empty" else (v if 20 <= i < 40 else 0)
            vr.append(os.path.join(d, "series.jsonl"), {"n": n, "try": "t%d" % n, "s": i * .5, "move": 5, "heights": [int(x), 100, 0, 0, 0]}, sync=False)


def test_room_map_rule():
    # the shower adds 20 low points to everything: a fixed line calls it all a fall, the room map takes it away
    fake("tile", "off", 2, [5, 6, 7, 8, 9], [20, 25, 30, 35, 8])
    fake("tile", "on", 22, [25, 26, 27, 28, 22], [45, 50, 55, 60, 25])
    m = [x for x in rc.room_map(rc.load(False)) if x["place"] == "tile"][0]
    assert m["raw"]["dry_drops"] == [4, 5] and m["raw"]["wet_false"] == [5, 5] and m["raw"]["wet_drops"] == [5, 5], m
    assert m["room"]["dry_drops"] == [4, 5] and m["room"]["wet_false"] == [0, 5] and m["room"]["wet_drops"] == [4, 5], m
    t = rc.room_text([m], False)
    assert "before any data" in t and "4 of 5 dummy drops found, 0 of 5" in t, t


def test_room_map_needs_both_tests():
    fake("half", "off", 2, [5] * 5, [20] * 5)
    assert not [x for x in rc.room_map(rc.load(False)) if x["place"] == "half"]
    assert "not enough data" in rc.room_text([], False)


def test_pilot_verdict():
    t = lambda k, hits, n: [{"kind": k, "alarms": int(i < hits)} for i in range(n)]
    v = lambda d, m: vr.pilot_verdict(t("drop", d, 4) + t("mat", m, 4))
    assert "Go on to the bathroom" in v(3, 4) and "misses the dummy (1 of 4)" in v(1, 4) and "missed falls by a person" in v(4, 2)
    code, out, _ = run(["test", "--pilot", "--place", "x", "--water", "on", "--height", "244"])
    assert code == 1 and "dry room" in out                     # a person never falls beside a running shower


if __name__ == "__main__":
    for name, f in sorted(globals().items()):
        if name.startswith("test_") and callable(f):
            f()
            print("ok ", name, flush=True)
