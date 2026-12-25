"""CAMERA_SPOT_V1, FURNITURE_V2: the setup screen says whether the camera is in a good place and what to change.
A drawn person walks through a drawn room; each deliberate mistake must give its own advice, and a good spot is
called good. (The same judge was tried on real public footage of four rooms, see HANDOVER.md.)"""
import importlib, json, os, sys, tempfile, time
import cv2
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "jetson-backend"))
import camera_spot as cs

W, H = 960, 540
rng = np.random.default_rng(3)
ROOM = np.full((H, W, 3), (150, 170, 180), np.uint8)
for _ in range(60):
    x, y = int(rng.integers(0, W - 90)), int(rng.integers(0, H - 80))
    cv2.rectangle(ROOM, (x, y), (x + int(rng.integers(20, 90)), y + int(rng.integers(20, 80))), tuple(int(v) for v in rng.integers(20, 235, 3)), -1)


def person(x, foot, tall, lean=0.0, sit=False):
    """17 body points of someone on their feet: head at foot - tall."""
    k = np.zeros((17, 3), np.float32)
    k[:, 2] = 0.9
    t = tall / (0.45 + 1 + 1.37)
    sh, hp = foot - 2.37 * t, foot - 1.37 * t
    sx = x - np.tan(np.radians(lean)) * t
    k[0:5, :2] = (sx, sh - 0.45 * t)
    k[5, :2], k[6, :2] = (sx + .35 * t, sh), (sx - .35 * t, sh)
    k[7:11, :2] = (sx, hp)
    k[11, :2], k[12, :2] = (x + .2 * t, hp), (x - .2 * t, hp)
    k[13:15, :2] = (x, hp + (.1 if sit else .7) * t)
    k[15:17, :2] = (x, foot)
    out = (k[:, 0] < 0) | (k[:, 0] >= W) | (k[:, 1] < 0) | (k[:, 1] >= H)
    k[out, 2] = 0.05
    return k


def walk(tall=300, foot=480, room=ROOM, secs=20, w=None, t0=1000.0, x=(150, 800), hide=False, fps=8, **kw):
    w = w or cs.SpotWatch()
    n = int(secs * fps)
    for i in range(n):
        k = person(x[0] + (x[1] - x[0]) * abs(((2.0 * i / n) % 2) - 1), foot, tall, **kw)
        if hide:
            k[13:17, 2] = 0.1
        w.update(room, [k], t0 + i / float(fps))
    return w, w.verdict(t0 + secs)


def test_good_spot():
    _, v = walk()
    assert v["state"] == "good" and v["progress"] == 1.0, v
    assert all(c["ok"] for c in v["checks"]), v


def test_each_mistake_gets_its_own_advice():
    for want, kw in (("Tilt the camera down", dict(foot=640)), ("Tilt the camera up", dict(foot=270, tall=300)),
                     ("Move the camera further back", dict(foot=900, tall=980)), ("Move the camera closer", dict(tall=90)),
                     ("Turn the camera level", dict(lean=15)), ("Put the camera higher", dict(hide=True)),
                     ("Turn on a light", dict(room=(ROOM * .1).astype(np.uint8))),
                     ("Wipe the lens", dict(room=cv2.GaussianBlur(ROOM, (0, 0), 14))),
                     ("Something may be covering", dict(room=np.full_like(ROOM, 90))),
                     ("Turn the camera away from the window", dict(room=np.where(np.arange(W)[None, :, None] < 300, 255, ROOM).astype(np.uint8)))):
        _, v = walk(**kw)
        assert v["state"] == "fix" and v["headline"].startswith(want), (want, v["headline"], v["state"])


def test_a_slow_camera_gets_its_answer_too():
    """SPOT_PACE_V1: a busy cloud camera looks once a second or less; the check hung at 98 % there."""
    for fps in (0.7, 1.0, 2.0, 5.0):
        _, v = walk(secs=40, fps=fps)
        assert v["state"] == "good", (fps, v["state"], v["headline"], v["progress"])
    _, v = walk(secs=5, fps=1.0)
    assert v["state"] != "good", "a few pictures are not a check"


def test_good_stays_good_until_something_changes():
    w, v = walk()
    assert v["state"] == "good"
    for i in range(400):                            # they sit down out of view and read the phone
        w.update(ROOM, [], 1020 + i / 4.0)
    v = w.verdict(1120)
    assert v["state"] == "good" and all(c["ok"] for c in v["checks"]) and v["progress"] == 1.0, v
    for i in range(4):
        w.update((ROOM * .1).astype(np.uint8), [], 1121 + i / 4.0)
    assert w.verdict(1122)["headline"] == "Turn on a light", "a new problem must still show"
    w, _ = walk()
    for i in range(8):
        w.update(np.roll(ROOM, 200, axis=1), [], 1021 + i / 4.0)
    assert w.verdict(1026)["state"] != "good", "the camera was moved after the check"


def test_no_verdict_before_someone_walked():
    w = cs.SpotWatch()
    for i in range(80):
        w.update(ROOM, [], 1000 + i / 8.0)
    v = w.verdict(1010)
    assert v["state"] == "walk" and "walk through the room" in v["headline"], v
    _, v = walk(x=(400, 402))                       # standing still in one place is not a check of the room
    assert v["state"] == "walk", v
    _, v = walk(sit=True)                           # nor is sitting
    assert v["state"] != "good", v


def test_moving_the_camera_starts_again():
    w, v = walk()
    assert v["state"] == "good"
    room2 = np.roll(ROOM, 200, axis=1)
    for i in range(8):
        w.update(room2, [], 1020.5 + i / 8.0)
    assert w.verdict(1021.5)["state"] == "moving" and not w.seen
    _, v = walk(room=room2, w=w, t0=1024.0)
    assert v["state"] == "good", v


def test_someone_close_by_is_not_a_moving_camera():
    w = cs.SpotWatch()
    w.update(ROOM, [], 1000.0)
    near = ROOM.copy()
    cv2.rectangle(near, (150, 0), (800, H), (60, 60, 60), -1)
    for i in range(1, 30):
        w.update(near, [person(475, 1000, 1000)], 1000 + i / 4.0)
    assert not w.moved_t, "a person filling the picture was taken for a moved camera"


def test_pictures_that_keep_stopping():
    w = cs.SpotWatch()
    for i in range(6):
        w.update(ROOM, [], 1000 + i * 5.0)
    assert "Wi-Fi" in w.verdict(1025.2)["headline"]


def test_costs_nothing_when_nobody_is_setting_up():
    d = tempfile.mkdtemp()
    cs.WANT, cs.RESET, cs.OUT = (os.path.join(d, n) for n in ("w", "r", "o"))
    cs._W.update(watch=None, chk=0.0, on=False, reset=0.0)
    cs.tick(ROOM, [])
    assert cs._W["watch"] is None and not os.path.exists(cs.OUT)
    open(cs.WANT, "w").close()
    cs.tick(ROOM, [], time.time() + 2)
    assert json.load(open(cs.OUT))["headline"]


def test_server_side():
    os.environ.setdefault("VIGIL_API_KEY", "k" * 32)
    d = tempfile.mkdtemp()
    os.environ["VIGIL_DB_PATH"] = os.path.join(d, "t.db")
    S = importlib.import_module("Server")
    S._ZONES_PATH = os.path.join(d, "fall_zones.json")
    S._SCENE_REF, S._SCENE_BANK, S._MOVED_FLAG = (os.path.join(d, n) for n in ("ref.jpg", "bank", "moved.json"))
    cs.WANT, cs.RESET, cs.OUT = (os.path.join(d, n) for n in ("w", "r", "o"))
    c, hd = S.app.test_client(), {"X-VIGIL-Key": S.API_KEY if hasattr(S, "API_KEY") else os.environ["VIGIL_API_KEY"]}
    assert c.get("/camera/spot").status_code in (401, 403)
    r = c.get("/camera/spot", headers=hd).get_json()
    assert r["state"] == "wait" and os.path.exists(cs.WANT) and not os.path.exists(cs.RESET), r
    json.dump({"state": "good", "headline": "x", "at": time.time()}, open(cs.OUT, "w"))
    assert c.get("/camera/spot", headers=hd).get_json()["state"] == "good"
    assert c.get("/camera/spot?again=1", headers=hd).get_json()["state"] == "wait" and os.path.exists(cs.RESET)
    json.dump({"state": "good", "headline": "x", "at": time.time() - 60}, open(cs.OUT, "w"))
    assert c.get("/camera/spot", headers=hd).get_json()["state"] == "wait", "an old answer was shown as current"
    z = [{"x1": .1, "y1": .1, "x2": .3, "y2": .3, "label": "Grandpa's futon"}] * 14
    r = c.post("/zones", json={"zones": z}, headers=hd).get_json()
    assert len(r["zones"]) == 12 and r["zones"][0]["label"] == "Grandpa's futon"
    c.post("/zones", json={"zones": [], "none": True}, headers=hd)
    assert os.path.exists(S._ZONES_PATH + ".none")
    c.post("/zones", json={"zones": z[:1]}, headers=hd)
    assert not os.path.exists(S._ZONES_PATH + ".none")


if __name__ == "__main__":
    bad = 0
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            try:
                f(); print("ok  ", n)
            except Exception as e:
                bad += 1; print("FAIL", n, type(e).__name__, str(e)[:300])
    print("ALL PASS" if not bad else "%d FAILED" % bad)
    sys.exit(bad)
