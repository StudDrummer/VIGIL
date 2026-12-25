"""POSE_COMPARE_V2: the switch decision never trades a missed fall or a new false alarm for speed, and a
model too slow for 12 frames a second is never recommended. Needs no camera, GPU or ultralytics."""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
os.environ["VIGIL_JETSON_DIR"] = TMP
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
import pose_compare as pc  # noqa: E402

fails = 0


def check(name, ok, extra=""):
    global fails
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else "   " + str(extra)))
    fails += 0 if ok else 1


base = {"caught": 6, "quiet": 8, "p95": 40.0}
check("same counts and fast enough: switch", pc.decide(base, {"caught": 6, "quiet": 8, "p95": 20.0})[0])
check("better counts: switch", pc.decide(base, {"caught": 7, "quiet": 9, "p95": 60.0})[0])
ok, why = pc.decide(base, {"caught": 5, "quiet": 9, "p95": 10.0})
check("one missed fall is never traded for speed", not ok and "misses 1 fall" in why[0], why)
ok, why = pc.decide(base, {"caught": 7, "quiet": 7, "p95": 10.0})
check("one new false alarm blocks a switch", not ok and "false alarm" in why[0], why)
ok, why = pc.decide(base, {"caught": 7, "quiet": 9, "p95": 120.0})
check("too slow for 12 fps blocks a switch", not ok and "p95" in why[0], why)
check("percentile of nothing is 0", pc.pct([], 95) == 0.0)
check("p95 of 1..100", abs(pc.pct(list(range(1, 101)), 95) - 95.05) < 0.01)

m = pc.default_models()
check("without engines: today's model then YOLO26 n and s", m == ["yolov8n-pose.pt", "yolo26n-pose.pt", "yolo26s-pose.pt"], m)
for stem in ("yolov8n-pose", "yolo26s-pose"):
    open(os.path.join(TMP, stem + ".engine"), "w").close()
m = pc.default_models()
check("engines are used when exported", m == ["yolov8n-pose.pt", os.path.join(TMP, "yolov8n-pose.engine"), "yolo26n-pose.pt",
                                             os.path.join(TMP, "yolo26s-pose.engine")], m)
check("the lab also tries models big enough to see someone lying down",
      pc.lab_models() == ["yolov8n-pose.pt", "yolo26n-pose.pt", os.path.join(TMP, "yolo26s-pose.engine"), "yolo11m-pose.pt", "yolo26m-pose.pt"],
      pc.lab_models())

# LAB_1224_V1: clips are scored by the whole alert path, across tracker ids and with falls that end out of view
import fall_eval  # noqa: E402
import fall_sim  # noqa: E402


def clip(steps, cut=None, ids=1):
    fr, tracks = fall_sim.sequence(steps, fps=6.0), {}
    for t, k in fr:
        if cut is None or t < cut:
            tracks.setdefault(int(t // (fr[-1][0] / ids + 1e-6)), []).append((5000.0 + t, k))
    return fall_eval.run_room(tracks, fall_sim.SHAPE, [], 5000.0, 5000.0 + fr[-1][0])


FALL = [("stand", 3), ("lie", 0.8), ("lie", 14)]
check("a fall is one alert", len(clip(FALL)) == 1, clip(FALL))
check("a fall is one alert when the tracker changes its id", len(clip(FALL, ids=5)) == 1, clip(FALL, ids=5))
check("a fall the model stops seeing still counts", len(clip(FALL, cut=4.6)) == 1, clip(FALL, cut=4.6))
check("standing about is no alert", clip([("stand", 4)] * 4) == [], clip([("stand", 4)] * 4))
# COMPARE_APART_V1: the whole program, with a stand-in model package: one model runs out of memory
import json  # noqa: E402
import subprocess  # noqa: E402

import cv2  # noqa: E402
import numpy as np  # noqa: E402

V, S = os.path.join(TMP, "fall_probes", "videos"), os.path.join(TMP, "stub", "ultralytics")
os.makedirs(V), os.makedirs(S)
for i in range(6):
    q = fall_sim.sequence(FALL, fps=6.0, seed=i)
    w = cv2.VideoWriter(os.path.join(V, "x_%02d_fall_a.mp4" % i), cv2.VideoWriter_fourcc(*"mp4v"), 15.0, (960, 540))
    for _ in q:
        w.write(np.zeros((540, 960, 3), np.uint8))
    w.release()
    json.dump({"times": [1e9 + t for t, _k in q]}, open(os.path.join(V, "x_%02d_fall_a.mp4.json" % i), "w"))
open(os.path.join(S, "__init__.py"), "w").write("""
import sys, os, types, numpy as np
sys.path.insert(0, %r)
import fall_sim
class A:
    def __init__(s, a): s.a = a
    def cpu(s): return s
    def numpy(s): return s.a
    def __len__(s): return len(s.a)
class YOLO:
    def __init__(s, m, task=None):
        open(os.path.join(os.environ["VIGIL_JETSON_DIR"], "ran.txt"), "a").write(m + chr(10))
        s.m, s.i, s.f = m, 0, [k for i in range(6) for _t, k in fall_sim.sequence([("stand", 3), ("lie", 0.8), ("lie", 14)], fps=6.0, seed=i)]
    def track(s, frame, **k):
        if "11m" in s.m: raise RuntimeError("NVML_SUCCESS == r INTERNAL ASSERT FAILED")
        assert bool(k.get("half")) == ("m-pose" in s.m)
        kp = s.f[s.i].copy(); s.i += 1; kp[:, :2] *= 960 / 2304
        return [types.SimpleNamespace(keypoints=types.SimpleNamespace(data=A(kp[None])), boxes=types.SimpleNamespace(id=A(np.array([1.0]))))]
""" % os.path.join(HERE, "..", "tools"))
env = dict(os.environ, PYTHONPATH=os.path.join(TMP, "stub"), VIGIL_COMPARE_WAIT_S="0")
cmd = [sys.executable, os.path.join(HERE, "..", "tools", "pose_compare.py"), "--only", "day"]
r = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=TMP)
table = [l.split()[:2] for l in r.stdout.splitlines() if l.endswith("one-person clips")]
check("one model out of memory: every other model still has its result", [x[1] for x in table] == ["6/6"] * 4, r.stdout[-1500:] + r.stderr[-800:])
check("... and it is named", "Could not run here" in r.stdout and "yolo11m-pose.pt" in r.stdout.split("Could not run here")[1][:80], r.stdout[-900:])
open(os.path.join(TMP, "ran.txt"), "w").close()
r = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=TMP)
check("run again: only the missing model is tried", set(open(os.path.join(TMP, "ran.txt")).read().split()) == {"yolo11m-pose.pt"}
      and len([l for l in r.stdout.splitlines() if l.endswith("one-person clips")]) == 4, r.stdout[-900:])

# POINTS_KEPT_V1: new fall rules (here: a new bed area) are tried on the kept body points, without running a model again
P = os.path.join(TMP, "fall_probes", "compare", "points")
check("the body points of every finished model and clip are kept", len(os.listdir(P)) == 24, sorted(os.listdir(P)))
json.dump([{"x1": 0.9, "y1": 0.9, "x2": 0.95, "y2": 0.95}], open(os.path.join(TMP, "fall_zones.json"), "w"))
open(os.path.join(TMP, "ran.txt"), "w").close()
r2 = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=TMP)
new = [l for l in r2.stdout.splitlines() if l.endswith("one-person clips")]
check("new rules: scored again from the kept points, no model run twice", set(open(os.path.join(TMP, "ran.txt")).read().split()) == {"yolo11m-pose.pt"}, r2.stdout[-900:])
check("... with the same table as before", new == [l for l in r.stdout.splitlines() if l.endswith("one-person clips")] and len(new) == 4, new)
open(os.path.join(P, sorted(os.listdir(P))[0]), "wb").write(b"cut off")
check("a file cut off half way is measured again, not trusted", pc.kept_points(os.path.join(P, sorted(os.listdir(P))[0])) is None)

check("the camera code's own clock is put back", fall_eval.am.time.time() > 1.6e9)
sys.argv = ["x", "--tracker", "t.yaml", "a.pt"]
check("options are read and removed", pc.arg("--tracker") == "t.yaml" and sys.argv == ["x", "a.pt"], sys.argv)
print("%d failed" % fails)
sys.exit(1 if fails else 0)
