#!/bin/bash
# PRELAB_V1: everything in the labs that does not need a person in front of the camera, in one go.
# Run on the Jetson, in tmux. About 30-60 minutes, then nothing is left but the camera trials.
# Safe to run again: finished engines are kept. The camera service is not changed or stopped.
#
#   tmux new -s prelab
#   bash ~/VIGIL/tools/prelab.sh
set -u
REPO="$(cd "$(dirname "$0")/.." && pwd)"
BASE="${VIGIL_JETSON_DIR:-$HOME/passive-health-moniter}"
OUT="$HOME/vigil_prelab.txt"
PASS=(); FAIL=()
step() {   # $1 name, rest = command
  local name="$1"; shift
  echo; echo "=== $name"
  if "$@" 2>&1; then PASS+=("$name"); else FAIL+=("$name"); fi
}
about() {
  date; tr -d '\0' < /proc/device-tree/model 2>/dev/null; echo
  head -1 /etc/nv_tegra_release 2>/dev/null
  sudo -n nvpmodel -q 2>/dev/null | head -2 || true
  free -h | sed -n 1,3p; df -h "$BASE" | tail -1
  echo "VIGIL $(git -C "$REPO" log -1 --format='%h %s' 2>/dev/null)"
  local free_gb; free_gb=$(df --output=avail -BG "$BASE" | tail -1 | tr -dc 0-9)
  [ "${free_gb:-0}" -ge 5 ] || { echo "Less than 5 GB free: the lab videos and engines may not fit."; return 1; }
}
services() {
  local s bad=0
  for s in vigil vigil-camera vigil-face; do printf '%-14s %s\n' "$s" "$(systemctl is-active "$s.service")"; done
  systemctl is-active -q vigil.service && systemctl is-active -q vigil-camera.service || bad=1
  python3 - "$BASE" <<'PY' || bad=1
import json, sys, time
try:
    d = json.load(open("/dev/shm/vigil_in_view.json")); age = time.time() - float(d.get("t", 0))
    print("camera last analysed %.0f s ago" % age); sys.exit(0 if age < 30 else 1)
except Exception as e:
    print("the camera is not being analysed (%s)" % e); sys.exit(1)
PY
  return $bad
}
main() {
  step "This Jetson" about
  step "Camera service" services
  step "Fall lab is ready" python3 "$REPO/tests/fall_lab.py" --check
  step "Recognition lab is ready" python3 "$REPO/tests/identity_lab.py" --check
  step "Fast models built" bash "$REPO/tools/export_engines.sh" --with-yolo26
  PY="$HOME/vigil-models/bin/python3"; [ -x "$PY" ] || PY=python3
  cd "$BASE" && step "Model speed on this Jetson" "$PY" "$REPO/tools/pose_compare.py" --speed
  echo; echo "================ RESULT"
  for s in "${PASS[@]:-}"; do [ -n "$s" ] && echo "  OK   $s"; done
  for s in "${FAIL[@]:-}"; do [ -n "$s" ] && echo "  FIX  $s"; done
  echo; echo "Saved to $OUT"
}
main > >(tee "$OUT") 2>&1
