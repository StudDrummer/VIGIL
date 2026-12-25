#!/usr/bin/env python3
"""MODEL_CHECK_V1 / POSE_COMPARE_V2: compare pose models on the fall lab's own video clips, on the Jetson.

    python3 ~/VIGIL/tests/fall_lab.py --video            # once: records a clip of every trial
    bash ~/VIGIL/tools/export_engines.sh                 # once: TensorRT engines (3-5x faster, same accuracy)
    python3 ~/VIGIL/tools/pose_compare.py                # today's model vs YOLO26 n, s, m and YOLO11 m
    python3 ~/VIGIL/tools/pose_compare.py --only night   # only the clips from the dark (or: --only day)
    python3 ~/VIGIL/tools/pose_compare.py A.pt B.engine  # any models, the first is the baseline
    python3 ~/VIGIL/tools/pose_compare.py --tracker ~/VIGIL/jetson-backend/vigil_botsort.yaml
    python3 ~/VIGIL/tools/pose_compare.py --speed        # speed only: needs no clips and nobody on camera
    python3 ~/VIGIL/tools/pose_compare.py --imgsz 384,640   # a 16:9 input (about 40% less work)

For every clip, each model finds people and their 17 body points, ByteTrack follows them (the same
tracker settings VIGIL uses), and the result goes through VIGIL's own fall detector with the room's
bed and couch areas. A clip whose name contains "_fall_" is a real fall; the others are ordinary
activity. It prints, per model: falls caught, ordinary activity left alone, frames per second on
this machine (p50 and p95 per frame, warm-up excluded), how often a person was found, average
body-point confidence and leg-point confidence, and extra track ids in one-person clips (ID switches).
Clips named _night_ (fall_lab --night) are also scored on their own.

Switch only if the new model catches at least as many falls, leaves ordinary activity alone at
least as well, and its p95 frame time still fits 12 frames a second. The camera service
(VIGIL_POSE_MODEL) is switched afterwards, together with its ultralytics version, never by this tool.
Nothing leaves the Jetson; the clips are read locally.
"""
import glob
import json
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.environ.get("VIGIL_JETSON_DIR", os.path.expanduser("~/passive-health-moniter"))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "jetson-backend"))


def load_zones():
    try:
        with open(os.path.join(BASE, "fall_zones.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


LOWER = [11, 12, 13, 14, 15, 16]          # hips, knees, ankles: the points the fall rules lean on


def pct(xs, q):
    """q-th percentile of a list (0 when empty)."""
    return float(np.percentile(xs, q)) if xs else 0.0


def keypoint_tracks(model, path, tracker_cfg, imgsz=None):
    """{track id: [(t, 17x3 keypoints in pixels)]}, frame size, and per-clip stats:
    per-frame ms, found ratio, mean conf, lower-body conf (POSE_COMPARE_V2)."""
    import cv2
    times = None
    try:
        with open(path + ".json") as f:
            times = json.load(f)["times"]
    except (OSError, ValueError, KeyError):
        pass
    cap = cv2.VideoCapture(path)
    tracks, n, found, confs, low, ms, shape = {}, 0, 0, [], [], [], None
    try:
        model.predictor = None                     # fresh tracker state for every clip
    except Exception:
        pass
    kw = {"imgsz": imgsz} if imgsz else {}
    if path and getattr(model, "vigil_half", False):
        kw["half"] = True                          # the bigger models in half precision: half the memory
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        shape = frame.shape
        t = times[n] if times and n < len(times) else n / 15.0
        n += 1
        t0 = time.time()
        r = model.track(frame, persist=True, tracker=tracker_cfg, verbose=False, **kw)[0]
        ms.append((time.time() - t0) * 1000.0)
        if r.keypoints is None or len(r.keypoints.data) == 0:
            continue
        found += 1
        kps = r.keypoints.data.cpu().numpy()
        ids = r.boxes.id.cpu().numpy().astype(int) if r.boxes is not None and r.boxes.id is not None else range(len(kps))
        for tid, kp in zip(ids, kps):
            tracks.setdefault(int(tid), []).append((t, kp.astype(np.float32)))
            confs.append(float(kp[:, 2].mean()))
            low.append(float(kp[LOWER, 2].mean()))
    cap.release()
    t0, t1 = (times[0], times[min(n, len(times)) - 1]) if times and n else (0.0, n / 15.0)
    return tracks, shape, {"span": (t0, t1),
                           "ms": ms[3:] or ms,           # the first frames include warm-up
                           "found": found / n if n else 0.0,
                           "conf": float(np.mean(confs)) if confs else 0.0,
                           "low": float(np.mean(low)) if low else 0.0}


def points_file(model, clip, tracker, imgsz):
    """POINTS_KEPT_V1: where the body points one model found in one clip are kept. Only dots and times, no picture."""
    import hashlib
    try:
        with open(tracker) as f:
            cfg = f.read()
    except OSError:
        cfg = str(tracker)
    d = os.path.join(BASE, "fall_probes", "compare", "points")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "%s__%s__%s.npz" % (os.path.basename(model), os.path.basename(clip)[:-4],
                                               hashlib.md5(json.dumps([cfg, imgsz]).encode()).hexdigest()[:6]))


def keep_points(path, tracks, shape, cs):
    rows = [(tid, t) for tid, v in tracks.items() for t, _k in v]
    kps = [k for v in tracks.values() for _t, k in v]
    with open(path + ".tmp", "wb") as f:
        np.savez_compressed(f, rows=np.array(rows, float).reshape(-1, 2), kps=np.array(kps, np.float32).reshape(-1, 17, 3),
                            shape=np.array(shape if shape is not None else ()), stats=json.dumps(cs, default=float))
    os.replace(path + ".tmp", path)


def kept_points(path):
    """What keypoint_tracks returned for this model and clip before, or None. New fall rules then take seconds to
    try on every model, instead of two hours on the Jetson."""
    try:
        with np.load(path, allow_pickle=False) as z:
            tracks = {}
            for (tid, t), k in zip(z["rows"], z["kps"]):
                tracks.setdefault(int(tid), []).append((float(t), k))
            return tracks, tuple(int(x) for x in z["shape"]) or None, json.loads(str(z["stats"]))
    except Exception:                               # none yet, or cut off half way: measure it
        return None


def decide(base, other, budget_ms=1000.0 / 12):
    """POSE_COMPARE_V2: switch only if falls caught and ordinary activity left alone are both at least as good,
    and the slow frames (p95) still fit 12 frames a second."""
    reasons = []
    if other["caught"] < base["caught"]:
        reasons.append("misses %d fall(s) the current model caught" % (base["caught"] - other["caught"]))
    if other["quiet"] < base["quiet"]:
        reasons.append("%d more false alarm(s)" % (base["quiet"] - other["quiet"]))
    if other["p95"] > max(budget_ms, base["p95"]):     # SWITCH_MODEL_V1: never slower than today's, measured the same way
        reasons.append("p95 %.0f ms is over the %.0f ms a frame that 12 fps allows" % (other["p95"], budget_ms))
    return (not reasons), reasons


def default_models():
    """Today's model, its TensorRT engine if exported, and the YOLO26 candidates (engines preferred)."""
    out = ["yolov8n-pose.pt"]
    for stem in ("yolov8n-pose", "yolo26n-pose", "yolo26s-pose"):
        eng = os.path.join(BASE, stem + ".engine")
        if os.path.exists(eng):
            out.append(eng)
        elif stem != "yolov8n-pose":
            out.append(stem + ".pt")
    return out


def lab_models():
    """LAB_1224_V1: for the clips, bigger models too: small ones lose people who are lying down, the moment that
    matters here. Today's model as an engine is left out: the same accuracy, already measured for speed."""
    return [m for m in default_models() if not m.endswith("yolov8n-pose.engine")] + ["yolo11m-pose.pt", "yolo26m-pose.pt"]


def arg(flag, default=None):
    if flag in sys.argv:
        i = sys.argv.index(flag)
        if i + 1 < len(sys.argv):
            v = sys.argv[i + 1]
            del sys.argv[i:i + 2]
            return v
    return default


def speed(models, n=200):
    """PRELAB_V1: how fast each model runs here and whether each tracker works with it. Needs no clips and no one
    in front of the camera: it uses a sample photo with people. The camera service keeps running, as it would."""
    import cv2
    import ultralytics
    from ultralytics import YOLO
    im = cv2.resize(cv2.imread(os.path.join(os.path.dirname(ultralytics.__file__), "assets", "bus.jpg")), (1280, 720))
    print("%-28s %-10s %-8s %-8s %-10s %s" % ("model", "tracker", "p50 ms", "p95 ms", "people", "fits 12 fps"))
    worked = 0
    for m in models:
        for cfg in ("vigil_bytetrack.yaml", "vigil_botsort.yaml"):
            path = os.path.join(HERE, "..", "jetson-backend", cfg)
            try:
                model, ms, seen = YOLO(m, task="pose"), [], 0
                for i in range(n):
                    t0 = time.time()
                    r = model.track(im, persist=True, tracker=path, verbose=False)[0]
                    if i >= 20:                                  # after warm-up
                        ms.append((time.time() - t0) * 1000.0)
                    seen = max(seen, len(r.boxes))
                print("%-28s %-10s %-8.1f %-8.1f %-10d %s" % (os.path.basename(m)[:28], cfg[6:-5], pct(ms, 50), pct(ms, 95),
                                                            seen, "yes" if pct(ms, 95) <= 1000.0 / 12 else "NO"), flush=True)
                worked += 1
            except Exception as e:
                print("%-28s %-10s could not run: %s" % (os.path.basename(m)[:28], cfg[6:-5], str(e)[:120]), flush=True)
    return worked


def saved_as(model, key):
    """Where one model's finished result is kept, and what it was measured on."""
    import hashlib
    d = os.path.join(BASE, "fall_probes", "compare")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "%s_%s.json" % (os.path.basename(model), hashlib.md5(json.dumps(key).encode()).hexdigest()[:8]))


def apart(models, key, options):
    """COMPARE_APART_V1: every model in its own process. The Jetson shares 8 GB between the camera service and
    this tool; on 2026-12-24 a bigger model ran out and the whole comparison was lost. Now the memory is given
    back after each model, one that does not fit costs only itself, and finished ones are not measured again."""
    import subprocess
    done, failed = {}, []
    for m in models:
        out = saved_as(m, key)
        for attempt in (1, 2):
            if os.path.exists(out):
                break
            code = subprocess.call([sys.executable, os.path.abspath(__file__), *options, "--save", out, m])
            if not os.path.exists(out):
                print("%s stopped (code %s)%s\n" % (m, code, ", trying once more" if attempt == 1 else ""), flush=True)
                if attempt == 1:
                    time.sleep(float(os.environ.get("VIGIL_COMPARE_WAIT_S", "20")))
        if os.path.exists(out):
            with open(out) as f:
                done[m] = json.load(f)
            print("%s: measured\n" % os.path.basename(m), flush=True)
        else:
            failed.append(m)
    if failed:
        print("Could not run here (most likely not enough memory): " + ", ".join(os.path.basename(m) for m in failed))
    return done


def main():
    if "--speed" in sys.argv:
        sys.argv.remove("--speed")
        sys.exit(0 if speed(sys.argv[1:] or default_models()) else 1)
    tracker = arg("--tracker")
    imgsz = arg("--imgsz")
    only = arg("--only")                            # day or night
    save = arg("--save")                            # one model, its result into this file
    table = arg("--json")                           # SWITCH_MODEL_V1: the whole table into this file, for switch_model.py
    options = [x for k, v in (("--tracker", tracker), ("--imgsz", imgsz), ("--only", only)) if v for x in (k, v)]
    if imgsz:
        imgsz = [int(x) for x in imgsz.split(",")] if "," in imgsz else int(imgsz)
    models = sys.argv[1:] or lab_models()
    clips = sorted(glob.glob(os.path.join(BASE, "fall_probes", "videos", "*.mp4")))
    if only:
        clips = [c for c in clips if ("_night" in c) == (only == "night")]
    if not clips:
        sys.exit("No clips yet. Run: python3 ~/VIGIL/tests/fall_lab.py --video")
    if not tracker:
        tracker = os.path.join(BASE, "vigil_bytetrack.yaml")
        if not os.path.exists(tracker):
            tracker = os.path.join(HERE, "..", "jetson-backend", "vigil_bytetrack.yaml")
    zones = load_zones()
    if save is None:
        with open(os.path.join(HERE, "..", "jetson-backend", "activity_monitor.py")) as f:
            rules = f.read()                        # new fall rules: measure again
        summary = apart(models, [[os.path.basename(c) for c in clips], zones, tracker, imgsz, rules], options)
        report(summary)
        if table:
            with open(table, "w") as f:
                json.dump({m: {k: summary[m][k] for k in ("caught", "falls", "quiet", "ordinary", "p50", "p95")}
                           for m in summary}, f)
        if summary and models[0] not in summary:
            print("\nToday's model (%s) was not measured, so no switch can be decided from this table." % models[0])
        return
    from ultralytics import YOLO                    # first: fall_eval stubs ultralytics if it is missing
    import fall_eval                                # VIGIL's own fall detector, replayed offline
    print("%d clips, %d bed/couch areas, tracker %s%s\n" % (len(clips), len(zones), os.path.basename(tracker),
                                                           ", imgsz %s" % (imgsz,) if imgsz else ""))
    summary = {}
    for m in models:
        kept = {c: kept_points(points_file(m, c, tracker, imgsz)) for c in clips}
        try:
            model = None if all(kept.values()) else YOLO(m, task="pose")
            if model is not None:
                model.vigil_half = os.path.basename(m).endswith("m-pose.pt")
        except Exception as e:
            print("%s: could not load (%s).\n  YOLO26 needs ultralytics 8.4 or newer; an .engine is made by "
                  "tools/export_engines.sh on this Jetson.\n" % (m, e))
            continue
        st = {"caught": 0, "falls": 0, "quiet": 0, "ordinary": 0, "ms": [], "found": [], "conf": [], "low": [],
              "extra_tracks": 0, "found_falls": [], "single": 0, "night_caught": 0, "night_falls": 0}
        print("== %s" % m)
        for c in clips:
            name = os.path.basename(c)
            is_fall = "_fall_" in name
            night = "_night" in name
            if kept[c] is None:
                kept[c] = keypoint_tracks(model, c, tracker, imgsz)
                keep_points(points_file(m, c, tracker, imgsz), *kept[c])
            tracks, shape, cs = kept[c]
            st["ms"] += cs["ms"]; st["found"].append(cs["found"]); st["conf"].append(cs["conf"]); st["low"].append(cs["low"])
            real = [v for v in tracks.values() if len(v) >= 5]
            if "two_people" not in name:            # one person in the clip: more than one track is an ID switch
                st["single"] += 1
                st["extra_tracks"] += max(0, len(real) - 1)
            alerted = shape is not None and bool(fall_eval.run_room(tracks, shape, zones, *cs["span"],
                                                                    one_person="two_people" not in name))
            if is_fall:
                st["found_falls"].append(cs["found"])
            if is_fall:
                st["falls"] += 1; st["caught"] += alerted
                if night:
                    st["night_falls"] += 1; st["night_caught"] += alerted
            else:
                st["ordinary"] += 1; st["quiet"] += not alerted
            print("  %-5s %-46s %s  tracks %d" % ("fall" if is_fall else "ok", name[:46],
                                                  ("RIGHT" if alerted == is_fall else "WRONG") + ("  (alert)" if alerted else "        "),
                                                  len(real)))
        st["p50"], st["p95"] = pct(st["ms"], 50), pct(st["ms"], 95)
        summary[m] = st
        with open(save + ".tmp", "w") as f:
            json.dump(st, f, default=float)
        os.replace(save + ".tmp", save)


def report(summary):
    if not summary:
        sys.exit("No model could be loaded.")
    print("\n%-28s %-8s %-9s %-7s %-7s %-7s %-11s %-6s %-6s %s" % ("model", "falls", "ordinary", "p50 ms", "p95 ms", "found", "seen falling",
                                                            "conf", "legs", "extra tracks"))
    for m, x in summary.items():
        print("%-28s %-8s %-9s %-7.1f %-7.1f %-7s %-11s %-6.2f %-6.2f %d in %d one-person clips%s" % (
            os.path.basename(m)[:28], "%d/%d" % (x["caught"], x["falls"]), "%d/%d" % (x["quiet"], x["ordinary"]),
            x["p50"], x["p95"], "%.0f%%" % (np.mean(x["found"]) * 100),
            "%.0f%%" % (np.mean(x["found_falls"] or [0]) * 100), np.mean(x["conf"]), np.mean(x["low"]),
            x["extra_tracks"], x["single"],
            "  night falls %d/%d" % (x["night_caught"], x["night_falls"]) if x["night_falls"] else ""))
    names = list(summary)
    base = summary[names[0]]
    print("\nCompared with %s (legs = mean confidence of hips, knees and ankles):" % os.path.basename(names[0]))
    ok_models = []
    for m in names[1:]:
        good, why = decide(base, summary[m])
        print("  %-28s %s" % (os.path.basename(m)[:28], "at least as good on every count" if good else "keep the current model: " + "; ".join(why)))
        if good:
            ok_models.append(m)
    if base["falls"] < 5 or base["caught"] == 0:
        print("\nToo little to decide on: %d fall clips, %d caught by today's model. No model is recommended."
              % (base["falls"], base["caught"]))
    elif ok_models:
        best = max(ok_models, key=lambda m: (summary[m]["caught"], summary[m]["quiet"], round(float(np.mean(summary[m]["found_falls"] or [0])), 2), np.mean(summary[m]["low"]), -summary[m]["p95"]))
        print("\nBest candidate: %s. Send this table. Do not switch the camera service yourself: it runs an older\n"
              "ultralytics, which has to be updated and tested together with the new model." % os.path.basename(best))


if __name__ == "__main__":
    main()
