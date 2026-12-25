"""NIGHT_LOOKS_V1: in night vision (a grey picture) people are compared only with how they look in night vision.
Night lab of 2026-12-24: the grey picture was compared with colour pictures, everyone scored the same (0.58 and 0.55),
so VIGIL said "Not sure" all night. A name is still never guessed: with no night looks yet, it stays "Not sure"."""
import os
import sys
import tempfile
import time

import numpy as np

os.environ["VIGIL_REID_NOLOAD"] = "1"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "jetson-backend"))
import person_hook as ph  # noqa: E402
import vigil_reid as vr  # noqa: E402

TMP = tempfile.mkdtemp()
rng = np.random.default_rng(5)
unit = lambda v: (v / np.linalg.norm(v)).astype(np.float32)
D = 64
WHO = {p: unit(rng.normal(size=D)) for p in ("ann", "bob", "cam")}
IR = unit(rng.normal(size=D)) * 1.6              # what every grey picture has in common


def look(p, night=False, n=6):
    return np.array([unit(WHO[p] + (IR if night else 0) + rng.normal(size=D) * 0.03) for _ in range(n)])


def grey(v=90):
    return np.repeat(rng.integers(v - 60, v + 60, (270, 480, 1), dtype=np.uint8), 3, axis=2)


COLOUR = rng.integers(0, 255, (270, 480, 3), dtype=np.uint8)
COLOUR[:, :, 2] = COLOUR[:, :, 0] // 2


def setup(night_known=(), names=("ann", "bob")):
    g = vr.Gallery(os.path.join(TMP, "g%d.npz" % rng.integers(1e9)))
    g.named = set(names)
    for p in names:
        g.add(p, look(p, n=12), pin=True)
    g.use_light(True)
    for p in night_known:
        g.add(p, look(p, True, 12), pin=True)
    g.use_light(False)
    ph._VR = type("V", (), {"GALLERY": g, "EMBEDDER": type("E", (), {"kind": "dinov2", "failed": False})()})
    ph._named_ids = lambda: set(names)
    ph._mode.update(mode="family", resident=None, t=time.time() + 1e6)
    for d in (ph._trk_fp, ph._trk_fp_t, ph._signatures, ph._track_to_pid, ph._evidence, ph._DAY_SURE):
        d.clear()
    for p in names:
        ph._signatures[p] = ph._PersonSignature(p)
    ph._LIGHT.update(night=False, since=None)
    return g


def dark():
    t = time.time()
    ph._light_tick(grey(), t)
    assert not ph._LIGHT["night"]                # one grey picture is not night
    ph._light_tick(grey(), t + 3)
    assert ph._LIGHT["night"]


def decide(p, night=True):
    ph._trk_fp[9] = list(look(p, night, 8))
    return ph._reid6_decide(9, {"c": [], "h": [], "n": 9}, set())[0]


def test_two_memories_survive_a_restart_and_are_forgotten_together():
    g = setup(night_known=("ann",))
    g.dirty = True
    g.save(force=True)
    h = vr.Gallery(g.path)
    assert set(h.vecs) == {"ann", "bob"} and len(h.vecs["ann"]) == 12
    h.use_light(True)
    assert set(h.vecs) == {"ann"} and h.pinned["ann"].all()
    h.merge("ann", "zoe")
    assert set(h.vecs) == {"zoe"}
    h.use_light(False)
    assert set(h.vecs) == {"zoe", "bob"}
    h.drop("zoe")
    assert set(h.vecs) == {"bob"} and h.everyone() == {"bob"}


def test_an_old_memory_file_still_loads():
    g = setup()
    g.dirty = True
    g.save(force=True)
    z = dict(np.load(g.path, allow_pickle=False))
    import json
    m = json.loads(str(z["meta"])); m.pop("night", None)
    z["meta"] = np.array(json.dumps(m))
    np.savez_compressed(g.path, **z)
    assert set(vr.Gallery(g.path).vecs) == {"ann", "bob"}


def test_day_and_night_pictures_are_told_apart():
    assert ph._is_grey(grey()) and ph._is_grey(np.full((270, 480, 3), 12, np.uint8)) and not ph._is_grey(COLOUR)


def test_named_in_the_dark_once_everyone_has_been_seen_there():
    setup(night_known=("ann", "bob")); dark()
    assert decide("ann") == "ann" and decide("bob") == "bob"
    assert decide("cam") in (None, "?")
    ph._light_tick(COLOUR, time.time() + 9); ph._light_tick(COLOUR, time.time() + 12)
    assert not ph._LIGHT["night"] and decide("bob", False) == "bob"


def test_never_a_guess_while_someone_is_not_known_in_the_dark():
    setup(); dark()
    assert decide("ann") == "?"
    assert not ph._reid6_new_ok(9, {"nobody": 50, "unsure": 0})      # and no "someone new" is made up
    setup(night_known=("ann",)); dark()
    assert decide("bob") == "?", "bob was called ann, the only one known in the dark"
    assert decide("ann") == "ann"                                     # unmistakably ann


def test_the_day_memory_is_never_mixed_with_grey_pictures():
    g = setup()
    t = time.time()
    ph._light_tick(grey(), t)
    assert not ph._light_ok()                    # the lights just went off: take no looks until it is certain
    ph._light_tick(grey(), t + 3)
    assert ph._light_ok() and g.night and not ph._trk_fp


def test_learns_the_dark_by_itself_only_from_someone_it_was_sure_of():
    g = setup()
    ph._DAY_SURE["ann"] = time.time()
    dark()
    assert ph._may_learn_look("ann", None) and not ph._may_learn_look("bob", None)
    ph._V8_VER[4] = "bob"                        # a person in the app said who this is
    assert ph._may_learn_look("bob", 4)
    ph._V8_VER.clear()
    g.add("bob", look("bob", True, 3))
    assert ph._may_learn_look("bob", None)       # known in the dark by now: the usual rules


def test_night_scores_do_not_change_what_was_learned_by_day():
    if ph._V8 is None:
        return
    setup(); n = len(ph._V8.stats["appearance"]["same"])
    dark()
    ph._V8.add_example("appearance", 0.5, True)
    assert len(ph._V8.stats["appearance"]["same"]) == n


if __name__ == "__main__":
    fails = 0
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            try:
                f(); print("ok  ", n)
            except Exception as e:
                fails += 1; print("FAIL", n, type(e).__name__, str(e)[:200])
    print("ALL PASS" if not fails else "%d FAILED" % fails)
    raise SystemExit(1 if fails else 0)
