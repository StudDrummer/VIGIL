#!/bin/bash
# ENGINES_V1: build TensorRT FP16 engines of the pose models on THIS Jetson, for tools/pose_compare.py.
# Run on the Jetson (not the Mac, not the cloud). It changes nothing the camera service uses: the
# service keeps running yolov8n-pose.pt until you set VIGIL_POSE_MODEL yourself after the comparison.
#
#   bash ~/VIGIL/tools/export_engines.sh                 # engine of today's model (same accuracy, 3-5x faster)
#   bash ~/VIGIL/tools/export_engines.sh --with-yolo26   # also YOLO26 n and s
#   bash ~/VIGIL/tools/export_engines.sh --only yolo11m-pose.pt   # just this one (tools/switch_model.py uses it)
#
# Everything is built in a separate Python (~/vigil-models, made on first run, using the Jetson's own
# torch and TensorRT), so the Python the camera service runs gets no new or upgraded packages.
#
# An engine only works on the Jetson and TensorRT version it was built on: run this again after a
# JetPack update. FP16 only: INT8 costs accuracy for under 1 ms, and keypoints are where it would show.
set -u
BASE="${VIGIL_JETSON_DIR:-$HOME/passive-health-moniter}"
cd "$BASE" || { echo "No $BASE. Set VIGIL_JETSON_DIR."; exit 1; }

echo "== This Jetson"
head -1 /etc/nv_tegra_release 2>/dev/null || echo "(no /etc/nv_tegra_release: not a Jetson?)"
tr -d '\0' < /proc/device-tree/model 2>/dev/null; echo
command -v nvpmodel >/dev/null && sudo -n nvpmodel -q 2>/dev/null | head -2 || echo "power mode: run 'sudo nvpmodel -q' to see it"
python3 -c "import ultralytics,torch;print('ultralytics',ultralytics.__version__,' torch',torch.__version__,' cuda',torch.cuda.is_available())" \
  || { echo "ultralytics is not importable with python3"; exit 1; }

export_one() {   # $1 python, $2 model
  local stem="${2%.pt}"
  if [ -f "$stem.engine" ]; then echo "  $stem.engine already built (delete it to rebuild)"; return 0; fi
  echo "== Building $stem.engine (takes 5-15 minutes; the camera keeps running)"
  "$1" - "$2" <<'PY'
import sys
from ultralytics import YOLO
m = YOLO(sys.argv[1])
try:
    out = m.export(format="engine", half=True, imgsz=640, device=0, verbose=False)
except TypeError:
    out = m.export(format="engine", quantize=16, imgsz=640, device=0, verbose=False)
print("  built", out)
PY
}

VENV="$HOME/vigil-models"
if [ ! -x "$VENV/bin/python3" ]; then
  echo "== Making $VENV (uses this Jetson's own torch and TensorRT; adds ultralytics 8.4+ only there)"
  # Hold torch, torchvision and numpy at the versions this Jetson already has: pip's own torch for ARM has
  # no GPU support, and a newer numpy breaks NVIDIA's build.
  CON="$(mktemp)"
  python3 - > "$CON" <<'PYC'
import importlib
for m in ("torch", "torchvision", "numpy"):
    try:
        print("%s==%s" % (m, importlib.import_module(m).__version__))
    except Exception:
        pass
PYC
  if ! python3 -m venv --system-site-packages "$VENV" || ! "$VENV/bin/pip" install -q -c "$CON" "ultralytics>=8.4.0"; then
    rm -rf "$VENV"        # so the next run starts clean instead of using a half-made one
    echo "Could not install ultralytics 8.4 in $VENV (if venv is missing: sudo apt install python3-venv)."
    echo "The camera service was not changed. Send this message; the other labs do not need this step."
    exit 1
  fi
fi
PY="$VENV/bin/python3"
"$PY" -c "import ultralytics;print('  ultralytics for the comparison:',ultralytics.__version__)"

"$PY" -c "import torch,sys;sys.exit(0 if torch.cuda.is_available() else 1)" \
  || { echo "That Python cannot see the Jetson's GPU, so engines cannot be built. Send this output."; exit 1; }

MODELS="yolov8n-pose.pt"
[ "${1:-}" = "--with-yolo26" ] && MODELS="$MODELS yolo26n-pose.pt yolo26s-pose.pt"
[ "${1:-}" = "--only" ] && [ -n "${2:-}" ] && MODELS="$2"
for m in $MODELS; do
  export_one "$PY" "$m" || echo "  could not build ${m%.pt}.engine (see the error above)"
done
echo
echo "Compare (same Python that built the engines):"
echo "  $PY ~/VIGIL/tools/pose_compare.py"
[ "${1:-}" = "--with-yolo26" ] || echo "For YOLO26 too:  bash ~/VIGIL/tools/export_engines.sh --with-yolo26"
ls -la "$BASE"/*.engine 2>/dev/null
