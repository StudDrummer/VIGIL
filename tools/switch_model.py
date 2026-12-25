#!/usr/bin/env python3
"""SWITCH_MODEL_V1: try a better pose model on this Jetson and keep it only if it is really better here.

    python3 ~/VIGIL/tools/switch_model.py            # YOLO11 m: build, test, switch, watch (about an hour, nobody on camera)
    python3 ~/VIGIL/tools/switch_model.py --undo     # back to the usual model

1. Builds the fast (TensorRT) version of the model. The camera keeps running.
2. Checks that the camera's own Python can run it.
3. Scores it on the lab clips next to today's model, with the camera running as in real life.
4. Switches only if it catches at least as many falls, raises no more false alarms and is not slower.
5. Watches the live camera for 10 minutes. Too slow, too little memory or restarts: the usual model comes back.
The camera program also goes back to the usual model by itself if this one ever stops working (POSE_SAFE_V1).
"""
import json
import os
import re
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.environ.get("VIGIL_JETSON_DIR", os.path.expanduser("~/passive-health-moniter"))
sys.path.insert(0, HERE)
TODAY = "yolov8n-pose.pt"
CHOICE = os.path.join(BASE, "pose_model.txt")
LOG = os.path.join(BASE, "camera.log")
SERVICE = "vigil-camera.service"
WATCH_S = 600
MIN_FREE_MB = 400


def say(*a):
    print(*a, flush=True)


def speeds(text):
    """[(pictures a second, model ms)] from the camera log."""
    return [(float(a), float(b)) for a, b in re.findall(r"\[PERF_DBG\] fps=([\d.]+) .*?infer_ms=(\d+)", text)]


def middle(xs):
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else 0.0


def free_mb():
    try:
        with open("/proc/meminfo") as f:
            return int(re.search(r"MemAvailable:\s+(\d+)", f.read()).group(1)) // 1024
    except (OSError, AttributeError):
        return 10 ** 6


def healthy(before, text, free, starts, engine=""):
    """(fine, why not) for the live camera with the new model. before = its usual speeds."""
    if "[POSE]" in text and "cannot be used" in text:
        return False, "the camera could not use it: " + text.split("[POSE]")[1].splitlines()[0].strip()
    if engine and "[INIT] Loading model: " + engine not in text:
        return False, "the camera service did not load it (it may name its own model)"
    if starts > 1:
        return False, "the camera program restarted %d times" % (starts - 1)
    if free < MIN_FREE_MB:
        return False, "only %d MB of memory left" % free
    now = speeds(text)
    if len(now) < 5:
        return False, "the camera gave too few speed readings"
    was, fps = middle([f for f, _ in before]), middle([f for f, _ in now])
    if fps < 5.0 or (was and fps < 0.85 * was):
        return False, "%.1f pictures a second, %.1f before" % (fps, was)
    return True, "%.1f pictures a second (%.1f before), %d MB of memory free" % (fps, was, free)


def tail(path, size=400000):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - size))
            return f.read().decode(errors="replace")
    except OSError:
        return ""


def since(path, start):
    """The log from byte `start` on (all of it if the log was started afresh)."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(start if f.tell() >= start else 0)
            return f.read().decode(errors="replace")
    except OSError:
        return ""


def restart():
    return subprocess.call(["sudo", "systemctl", "restart", SERVICE]) == 0


def back(why):
    if os.path.exists(CHOICE):
        os.remove(CHOICE)
    ok = restart()
    say("\nPut the usual model (%s) back: %s." % (TODAY, why))
    if not ok:
        say("The camera could not be restarted from here. Run: sudo systemctl restart %s" % SERVICE)
    return 1


def main():
    if "--undo" in sys.argv:
        return 0 if back("you asked for it") else 0
    stem = next((a for a in sys.argv[1:] if not a.startswith("-")), "yolo11m-pose").replace(".pt", "").replace(".engine", "")
    engine = os.path.join(BASE, stem + ".engine")
    py = os.path.expanduser("~/vigil-models/bin/python3")
    py = py if os.path.exists(py) else "python3"
    if subprocess.call(["sudo", "-v"]):
        say("The password is needed to restart the camera later.")
        return 1

    def awake():                                     # the password is not asked again an hour later
        while True:
            time.sleep(60)
            subprocess.call(["sudo", "-n", "-v"], stderr=subprocess.DEVNULL)
    threading.Thread(target=awake, daemon=True).start()

    say("\n== 1 of 4: the fast version of %s" % stem)
    subprocess.call(["bash", os.path.join(HERE, "export_engines.sh"), "--only", stem + ".pt"])
    if not os.path.exists(engine):
        say("\nIt could not be built (see above). Nothing was changed: the camera runs as before.")
        return 1

    say("\n== 2 of 4: can the camera's own Python run it?")
    test = ("import sys,numpy as np;from ultralytics import YOLO;m=YOLO(sys.argv[1],task='pose');"
            "r=m.predict(np.zeros((720,1280,3),np.uint8),verbose=False)[0];"
            "sys.exit(0 if r.keypoints is not None and tuple(r.keypoints.data.shape[1:])==(17,3) else 3)")
    if subprocess.call(["python3", "-c", test, engine], cwd=BASE):
        say("\nNo. Nothing was changed: the camera runs as before. Send this output.")
        return 1
    say("yes")

    say("\n== 3 of 4: the lab clips (nobody needed; leave this running)")
    out = os.path.join(BASE, "fall_probes", "switch_model.json")
    if os.path.exists(out):
        os.remove(out)
    subprocess.call([py, os.path.join(HERE, "pose_compare.py"), "--json", out, TODAY, engine], cwd=BASE)
    try:
        with open(out) as f:
            t = json.load(f)
        old, new = t[TODAY], t[engine]
    except (OSError, ValueError, KeyError):
        say("\nThe comparison did not finish. Nothing was changed: the camera runs as before.")
        return 1
    import pose_compare
    good, why = pose_compare.decide(old, new)
    if not good or old["falls"] < 5:
        say("\nNot switched: %s. The camera runs as before." % ("; ".join(why) or "too few fall clips to decide"))
        return 1

    say("\n== 4 of 4: switching, then watching the live camera for %d minutes" % (WATCH_S // 60))
    before = speeds(tail(LOG))[-40:]
    start = os.path.getsize(LOG) if os.path.exists(LOG) else 0
    if os.path.exists(CHOICE + ".starts"):
        os.remove(CHOICE + ".starts")
    with open(CHOICE, "w") as f:
        f.write(engine + "\n")
    try:
        if not restart():
            return back("the camera did not restart")
        lowest = free_mb()
        for _ in range(WATCH_S // 10):
            time.sleep(10)
            lowest = min(lowest, free_mb())
            text = since(LOG, start)
            if "cannot be used" in text or text.count("[INIT] Loading model") > 1 or lowest < MIN_FREE_MB:
                break
        text = since(LOG, start)
        ok, what = healthy(before, text, lowest, text.count("[INIT] Loading model"), engine)
    except KeyboardInterrupt:
        return back("stopped before the check was finished")
    if not ok:
        return back(what)
    say("\nDONE. The camera now runs %s: %s." % (stem, what))
    say("Falls %d of %d (before: %d), ordinary activity left alone %d of %d (before: %d)." % (
        new["caught"], new["falls"], old["caught"], new["quiet"], new["ordinary"], old["quiet"]))
    say("To go back at any time:  python3 ~/VIGIL/tools/switch_model.py --undo")
    return 0


if __name__ == "__main__":
    sys.exit(main())
