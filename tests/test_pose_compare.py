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
sys.argv = ["x", "--tracker", "t.yaml", "a.pt"]
check("options are read and removed", pc.arg("--tracker") == "t.yaml" and sys.argv == ["x", "a.pt"], sys.argv)
print("%d failed" % fails)
sys.exit(1 if fails else 0)
