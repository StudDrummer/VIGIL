"""SWITCH_MODEL_V1 / POSE_SAFE_V1: a new pose model can never leave a home without a working camera."""
import json
import os
import subprocess
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
import fall_eval  # noqa: E402  (stands in for ultralytics where it is missing)
import numpy as np  # noqa: E402
import switch_model as sm  # noqa: E402

am = fall_eval.am
fails = 0


def check(name, ok, extra=""):
    global fails
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else "   " + str(extra)[:900]))
    fails += 0 if ok else 1


TMP = tempfile.mkdtemp()
am.MODEL_FILE = os.path.join(TMP, "pose_model.txt")
os.environ.pop("VIGIL_POSE_MODEL", None)
check("no choice made: the usual model", am._chosen_model() == am.SAFE_MODEL)
ENG = os.path.join(TMP, "big-pose.engine")
open(am.MODEL_FILE, "w").write(ENG + "\n")
check("the chosen model is used", am._chosen_model() == ENG)
os.environ["VIGIL_POSE_MODEL"] = "x-pose.pt"
check("the service's own setting wins", am._chosen_model() == "x-pose.pt")
del os.environ["VIGIL_POSE_MODEL"]


def loader(shape=(0, 17, 3), broken=False):
    def load(name):
        if broken and name != am.SAFE_MODEL:
            raise RuntimeError("NVML_SUCCESS == r INTERNAL ASSERT FAILED")
        kp = None if shape is None else types.SimpleNamespace(data=np.zeros(shape))
        return types.SimpleNamespace(name=name, predict=lambda *a, **k: [types.SimpleNamespace(keypoints=kp)])
    return load


got = lambda load, name=ENG: am._load_pose_model(name, load).name
check("its file is missing: the usual model", got(loader()) == am.SAFE_MODEL)
open(ENG, "w").close(); os.remove(am.MODEL_FILE + ".starts")
check("a model that works is used", got(loader()) == ENG)
check("out of memory: the usual model", got(loader(broken=True)) == am.SAFE_MODEL)
os.remove(am.MODEL_FILE + ".starts")
check("no body points: the usual model", got(loader(shape=None)) == am.SAFE_MODEL)
os.remove(am.MODEL_FILE + ".starts")
seen = [got(loader()) for _ in range(5)]
check("restarting over and over: the usual model from the 4th start", seen == [ENG] * 3 + [am.SAFE_MODEL] * 2, seen)
check("starts long ago do not count", not am._too_many_starts(now=am.time.time() + 5000))

L = "[INIT] Loading model: a\n" + "[PERF_DBG] fps=%s loop_ms=100 infer_ms=%d plot_ms=40 other_ms=20\n" * 6
usual = sm.speeds(L % ((8.0, 46) * 6))
check("speeds are read from the log", usual == [(8.0, 46.0)] * 6, usual)
check("as fast as before: kept", sm.healthy(usual, L % ((7.6, 50) * 6), 1500, 1)[0])
check("clearly slower: back", not sm.healthy(usual, L % ((5.5, 90) * 6), 1500, 1)[0])
check("little memory left: back", not sm.healthy(usual, L % ((8.0, 46) * 6), 200, 1)[0])
check("restarted: back", not sm.healthy(usual, L % ((8.0, 46) * 6), 1500, 2)[0])
check("no readings: back", not sm.healthy(usual, "[INIT] Loading model: a\n", 1500, 1)[0])
check("the camera refused it: back", not sm.healthy(usual, L % ((8.0, 46) * 6) + "[POSE] big cannot be used (x). Using y\n", 1500, 1)[0])

check("the service loads its own model instead: back", not sm.healthy(usual, L % ((8.0, 46) * 6), 1500, 1, "/x/big.engine")[0])

# the whole tool, with stand-ins for sudo, the engine builder, the comparison and the camera
B, BIN = os.path.join(TMP, "base"), os.path.join(TMP, "bin")
os.makedirs(os.path.join(B, "fall_probes")), os.makedirs(BIN), os.makedirs(os.path.join(TMP, "tools"))
for f in ("switch_model.py", "pose_compare.py"):
    open(os.path.join(TMP, "tools", f), "w").write(open(os.path.join(HERE, "..", "tools", f)).read()
                                                   .replace("time.sleep(10)", "time.sleep(0)"))
open(os.path.join(TMP, "tools", "export_engines.sh"), "w").write('[ -n "$NOBUILD" ] || touch "$VIGIL_JETSON_DIR/${2%.pt}.engine"\n')
open(os.path.join(BIN, "sudo"), "w").write("""#!/bin/bash
[ "$2" = restart ] || exit 0
echo restarted >> "$VIGIL_JETSON_DIR/restarts"
m=$(cat "$VIGIL_JETSON_DIR/pose_model.txt" 2>/dev/null || echo usual)
echo "[INIT] Loading model: $m" >> "$VIGIL_JETSON_DIR/camera.log"
for i in 1 2 3 4 5 6 7; do echo "[PERF_DBG] fps=${LIVE_FPS:-8.0} loop_ms=125 infer_ms=50 plot_ms=60 other_ms=20" >> "$VIGIL_JETSON_DIR/camera.log"; done
""")
real = sys.executable
open(os.path.join(BIN, "python3"), "w").write("""#!/bin/bash
if [ "$1" = -c ]; then exit ${NORUN:-0}; fi
echo "{\\"yolov8n-pose.pt\\":{\\"caught\\":24,\\"falls\\":25,\\"quiet\\":13,\\"ordinary\\":18,\\"p50\\":60,\\"p95\\":90},\\"$5\\":{\\"caught\\":${CAUGHT:-25},\\"falls\\":25,\\"quiet\\":14,\\"ordinary\\":18,\\"p50\\":40,\\"p95\\":${P95:-70}}}" > "$3"
""")
for f in os.listdir(BIN):
    os.chmod(os.path.join(BIN, f), 0o755)


def tool(*args, **env):
    for f in ("pose_model.txt", "restarts", "yolo11m-pose.engine"):
        if os.path.exists(os.path.join(B, f)) and "--undo" not in args:
            os.remove(os.path.join(B, f))
    open(os.path.join(B, "camera.log"), "w").write("[PERF_DBG] fps=8.0 loop_ms=125 infer_ms=46 plot_ms=60 other_ms=19\n" * 10)
    e = dict(os.environ, VIGIL_JETSON_DIR=B, HOME=TMP, PATH=BIN + ":" + os.environ["PATH"], **env)
    r = subprocess.run([real, os.path.join(TMP, "tools", "switch_model.py"), *args], capture_output=True, text=True, env=e)
    chosen = os.path.exists(os.path.join(B, "pose_model.txt"))
    n = len(open(os.path.join(B, "restarts")).readlines()) if os.path.exists(os.path.join(B, "restarts")) else 0
    return chosen, n, r.stdout + r.stderr


c, n, o = tool()
check("better and fast: switched and kept", c and n == 1 and "DONE" in o, o)
c, n, o = tool("--undo")
check("undo: the usual model, camera restarted", not c and n == 2, (c, n, o))
for name, env in (("cannot be built", {"NOBUILD": "1"}), ("cannot be run by the camera's Python", {"NORUN": "1"}),
                  ("misses a fall today's model caught", {"CAUGHT": "23"}), ("too slow on the clips", {"P95": "120"})):
    c, n, o = tool(**env)
    check(name + ": the camera is never touched", not c and n == 0, (c, n, o))
c, n, o = tool(LIVE_FPS="5.2")
check("slow on the live camera: put back by itself", not c and n == 2 and "Put the usual model" in o, (c, n, o))
P2 = os.path.join(TMP, "quick.starts")
seen = [am._too_many_starts(now=5000.6 + 0.01 * i, path=P2) for i in range(4)]
check("starts within the same second all count (START_TIMES_V1)", seen == [False] * 3 + [True], seen)
print("%d failed" % fails)
sys.exit(1 if fails else 0)
