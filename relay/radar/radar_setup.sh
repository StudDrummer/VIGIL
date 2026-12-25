#!/bin/bash
# RADAR_SETUP_V1: prepares a VIGIL box (Raspberry Pi 3) for the DFRobot C1001 radar on pins 2, 6, 8 and 10.
# Safe to run any number of times. VIGIL's own camera software is not touched.
#
#   sudo bash radar_setup.sh              turn the serial pins on (then restart the box once)
#   sudo bash radar_setup.sh --status     what is set now
#   sudo bash radar_setup.sh --live-on 244 upstairs   after the tests: report real falls, always on
#                                         (244 = floor to radar in cm, then the room's name)
#   sudo bash radar_setup.sh --live-off   stop that
#   sudo bash radar_setup.sh --undo       put everything back as it was
#
# On a Pi 3 the good serial port belongs to Bluetooth and the pins carry the login console. VIGIL uses
# neither, so Bluetooth is turned off, the port goes to the pins, and the console is taken off them.
set -euo pipefail
ROOT="${VIGIL_ROOT:-}"                        # tests run this on a pretend system
[ -n "$ROOT" ] || [ "$(id -u)" = 0 ] || { echo "Run with sudo:  sudo bash $0 $*"; exit 1; }
RAW="${VIGIL_RAW:-https://raw.githubusercontent.com/StudDrummer/VIGIL/main/relay/radar}"
DST="$ROOT/opt/vigil-radar"
UNIT="$ROOT/etc/systemd/system/vigil-radar.service"
BOOT="$ROOT/boot/firmware"; [ -f "$BOOT/config.txt" ] || BOOT="$ROOT/boot"
CFG="$BOOT/config.txt"; CMD="$BOOT/cmdline.txt"
FILES="vigil_radar.py radar_sim.py radar_charts.py radar_setup.sh"
A="# VIGIL radar begin"; Z="# VIGIL radar end"
ok()  { echo "  [ OK ]  $*"; }
fix() { echo "  [FIX ]  $*"; }
sctl() { if [ -n "$ROOT" ]; then echo "systemctl $*" >> "$ROOT/systemctl.log"; else systemctl "$@"; fi; }

[ -f "$CFG" ] && [ -f "$CMD" ] || { fix "This does not look like a Raspberry Pi (no $CFG)."; exit 1; }

swap_in() {   # swap_in NEW FILE: the file is whole at every moment, even if the plug is pulled now
  if cmp -s "$1" "$2"; then rm -f "${1:?}"; return 1; fi
  sync "$1"; mv -f "$1" "$2"; sync; return 0
}
without_block() { sed "/^$A\$/,/^$Z\$/d" "$CFG"; }
drop_downloads() { local f; for f in $FILES; do rm -f "${DST:?}/${f:?}.new"; done; }

status() {
  if grep -q "^$A\$" "$CFG" && ! grep -qE 'console=(serial0|ttyAMA0|ttyS0)' "$CMD"; then ok "serial pins set up"
  else fix "serial pins not set up:  sudo bash $0"; return 1; fi
  if [ -L "$ROOT/dev/serial0" ] && readlink "$ROOT/dev/serial0" | grep -q ttyAMA0; then ok "the pins are on (serial0 is the good port)"
  else fix "restart the box once:  sudo reboot"; return 1; fi
}

case "${1:-}" in
--status) status || exit 1 ;;

--undo)
  sctl disable --now vigil-radar >/dev/null 2>&1 || true
  rm -f "${UNIT:?}"; sctl daemon-reload || true
  without_block > "$CFG.new"; swap_in "$CFG.new" "$CFG" || true
  if [ -f "$DST/cmdline.console" ]; then                    # the exact console words that were taken away
    W=$(cat "$DST/cmdline.console")
    [ -z "$W" ] || grep -qF "$W" "$CMD" || { sed "1 s|^|$W |" "$CMD" > "$CMD.new"; swap_in "$CMD.new" "$CMD" || true; }
    rm -f "${DST:?}/cmdline.console"
  fi
  ok "back as it was. Your results in $DST/results are kept. Restart the box:  sudo reboot" ;;

--live-on)
  H="${2:-}"; ROOM="${3:-Bathroom}"
  echo "$H" | grep -qE '^[0-9]{3}$' && [ "$H" -ge 180 ] && [ "$H" -le 350 ] || { fix "Say how high the radar is, in cm (180 to 350):  sudo bash $0 --live-on 244 Bathroom"; exit 1; }
  echo "$ROOM" | grep -qE "^[A-Za-z0-9 '-]{1,40}\$" || { fix "Use only letters, numbers and spaces for the room."; exit 1; }
  ID=$(echo "$ROOM" | tr 'A-Z ' 'a-z-' | tr -cd 'a-z0-9-')
  mkdir -p "$(dirname "$UNIT")"
  cat > "$UNIT" <<EOF
[Unit]
Description=VIGIL bathroom radar (falls to VIGIL Cloud)
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0
[Service]
ExecStart=/usr/bin/python3 /opt/vigil-radar/vigil_radar.py live --height $H --room "$ROOM" --sensor-id "radar-$ID"
Restart=always
RestartSec=5
[Install]
WantedBy=multi-user.target
EOF
  sctl daemon-reload; sctl enable vigil-radar; sctl restart vigil-radar
  ok "live: a fall seen by the radar in $ROOM now sends a real VIGIL alert. Watch it:  journalctl -u vigil-radar -f" ;;

--live-off)
  sctl disable --now vigil-radar || true
  ok "live radar is off" ;;

"")
  echo "== VIGIL radar on this box"
  mkdir -p "$DST"
  HERE="$(cd "$(dirname "$0")" && pwd)"
  GOT=0
  for f in $FILES; do
    if [ -f "$HERE/vigil_radar.py" ] && [ "$HERE" != "$(cd "$DST" && pwd)" ]; then cp "$HERE/$f" "$DST/$f.new"; GOT=$((GOT+1))
    elif curl -fsSL --retry 5 --retry-delay 2 --max-time 60 "$RAW/$f" -o "$DST/$f.new"; then GOT=$((GOT+1)); fi
  done
  # all or nothing: never a new program with an old helper, never one that does not even start
  if [ "$GOT" = 4 ] && python3 -m py_compile "$DST/vigil_radar.py.new" "$DST/radar_sim.py.new" "$DST/radar_charts.py.new" 2>/dev/null && bash -n "$DST/radar_setup.sh.new"; then
    for f in $FILES; do mv -f "$DST/$f.new" "$DST/$f"; chmod 755 "$DST/$f"; done
    ok "radar program installed"
  else
    drop_downloads
    if [ -f "$DST/vigil_radar.py" ]; then echo "  [ -- ]  could not download the newest version: keeping the copy already here"
    else fix "Could not download the radar program. Check the box's internet and run this again."; exit 1; fi
  fi

  CHANGED=""
  { without_block; printf '%s\n[all]\nenable_uart=1\ndtoverlay=disable-bt\n%s\n' "$A" "$Z"; } > "$CFG.new"
  swap_in "$CFG.new" "$CFG" && CHANGED=1
  W=$(grep -oE 'console=(serial0|ttyAMA0|ttyS0)(,[0-9a-z]+)?' "$CMD" | tr '\n' ' ' | sed 's/ $//' || true)
  if [ -n "$W" ]; then
    sed -E 's/console=(serial0|ttyAMA0|ttyS0)(,[0-9a-z]+)? ?//g' "$CMD" > "$CMD.new"
    grep -q 'root=' "$CMD.new" || { rm -f "${CMD:?}.new"; fix "cmdline.txt looks unusual, so it was not changed."; exit 1; }
    echo "$W" > "$DST/cmdline.console"
    swap_in "$CMD.new" "$CMD" && CHANGED=1
  fi
  for u in serial-getty@ttyAMA0 serial-getty@ttyS0 hciuart; do sctl disable --now "$u" >/dev/null 2>&1 || true; done
  if [ -n "$CHANGED" ]; then ok "serial pins set up"; echo; echo "Restart the box once now:  sudo reboot"
  else status || true; fi ;;
*) sed -n '2,13p' "$0"; exit 1 ;;
esac
