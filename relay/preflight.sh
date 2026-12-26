#!/bin/bash
# PREFLIGHT_V1: run on every box at home before it travels. It ends READY TO SHIP only when
# everything a family's home will need is already true on this box.
#
#   sudo bash ~/VIGIL/relay/preflight.sh                  check everything
#   sudo bash ~/VIGIL/relay/preflight.sh --hotspot-test   also open the box's setup Wi-Fi for
#                                                         2 minutes: look for it on your iPhone
#   sudo bash ~/VIGIL/relay/preflight.sh --result         read what the hotspot test saw
#
# What went wrong on the first India trip, and what this checks for each:
#   - the box ran old code and could not update without internet  -> code must equal 'stable'
#   - no Wi-Fi of the destination saved, no cable                  -> warns unless one is saved
#   - the setup Wi-Fi could not be found on the iPhone             -> the hotspot test, on a real phone
#   - nobody at home could reach the box to help                   -> Tailscale up, never expiring
set -uo pipefail
[ "$(id -u)" = 0 ] || { echo "Run with sudo:  sudo bash $0 $*"; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"; REPO="$(dirname "$HERE")"
ENV=/etc/vigil-relay.env; DST=/opt/vigil-relay; RES=/var/lib/vigil-relay/hotspot_test.txt
BAD=0; WARN=0
ok()   { printf "  [ OK ]  %s\n" "$*"; }
warn() { printf "  [WARN]  %s\n" "$*"; WARN=$((WARN+1)); }
bad()  { printf "  [FAIL]  %s\n" "$*"; BAD=$((BAD+1)); }
get()  { grep "^$1=" $ENV 2>/dev/null | head -1 | cut -d= -f2-; }

if [ "${1:-}" = "--result" ]; then
  [ -f $RES ] && cat $RES || echo "No hotspot test yet: sudo bash $0 --hotspot-test"
  exit 0
fi

if [ "${1:-}" = "--hotspot-test" ]; then
  SSID="VIGIL-$(get VIGIL_CAMERA_ID)"
  echo "Opening $SSID for 2 minutes. This box leaves the Wi-Fi meanwhile (an SSH session drops; log in"
  echo "again in 3 minutes and run:  sudo bash $0 --result)"
  echo
  echo "On your iPhone now: Settings > Wi-Fi. $SSID should appear in the list within 30 seconds."
  echo "Tap it, type the setup code from the card (capitals, no dash). It should join."
  nohup bash -c "
    exec >$RES 2>&1
    echo \"hotspot test \$(date '+%Y-%m-%d %H:%M')\"
    mkdir -p /run/vigil-relay; touch /run/vigil-relay/open-setup
    sleep 40
    echo '--- 40 s after asking:'
    iw dev wlan0 info | grep -E 'ssid|type|channel' | sed 's/^\s*/  /'
    nmcli -t -f NAME,DEVICE connection show --active | grep -q '^vigil-setup:' && echo '  RESULT: setup Wi-Fi is UP' || echo '  RESULT: setup Wi-Fi did NOT come up'
    nmcli -g 802-11-wireless-security.pmf,802-11-wireless.powersave,802-11-wireless.hidden connection show vigil-setup 2>/dev/null | tr '\n' ' ' | sed 's/^/  pmf, powersave, hidden: /'; echo
    sleep 80
    n=\$(iw dev wlan0 station dump | grep -c Station)
    echo \"--- phones that joined during the test: \$n\"
    [ \"\$n\" -gt 0 ] && echo '  RESULT: a phone joined the setup Wi-Fi' || echo '  (no phone joined; fine if you only looked for it in the list)'
    systemctl restart vigil-wifi-setup
    python3 -c 'import sys; sys.path.insert(0, \"$DST\"); import wifi_setup as w; w.hotspot_off()'
    sleep 30
    nmcli -t -f ACTIVE,SSID dev wifi | grep '^yes' | sed 's/^yes:/--- back on Wi-Fi: /' || echo '--- not back on Wi-Fi yet (it keeps retrying)'
  " >/dev/null 2>&1 &
  exit 0
fi

echo "== Code"
bash "$REPO/relay/enable_autoupdate.sh" >/dev/null 2>&1
$DST/autoupdate.sh >/dev/null 2>&1 || true
git -C "$REPO" fetch -q origin stable 2>/dev/null
WANT=$(git ls-remote https://github.com/StudDrummer/VIGIL.git refs/heads/stable 2>/dev/null | cut -c1-40)
HAVE=$(cat $DST/VERSION 2>/dev/null)
if [ -n "$WANT" ] && [ "$HAVE" = "$WANT" ]; then ok "newest tested code (${HAVE:0:7})"
elif [ -z "$WANT" ]; then warn "could not reach GitHub to compare (have ${HAVE:0:7})"
else bad "code is ${HAVE:0:7}, newest is ${WANT:0:7}: sudo $DST/autoupdate.sh"; fi
grep -q SAVED_SSID_V1 $DST/wifi_setup.py 2>/dev/null && grep -q HOTSPOT_VISIBLE_V1 $DST/wifi_setup.py \
  && ok "setup Wi-Fi fixes present" || bad "setup Wi-Fi fixes missing: ship them to 'stable', then sudo $DST/autoupdate.sh"

echo "== This box's identity"
CAM=$(get VIGIL_CAMERA_ID); CODE=$(get VIGIL_SETUP_CODE | tr -cd 'A-Za-z0-9')
[ -n "$CAM" ] && ok "camera: $CAM (setup Wi-Fi VIGIL-$CAM)" || bad "no camera settings in $ENV"
[ ${#CODE} -ge 8 ] && ok "setup code saved (Wi-Fi password ${CODE:0:2}......)" || bad "no setup code: the setup Wi-Fi would use 'vigilsetup'. Add VIGIL_SETUP_CODE=<card code> to $ENV"
[ -n "$(get VIGIL_CLOUD_HOST)" ] && [ -n "$(get VIGIL_STREAM_PASS)" ] && ok "cloud address and key saved" || bad "cloud settings missing in $ENV"
if [ -n "$(get VIGIL_TAPO_USER)" ]; then ok "camera account saved ($(get VIGIL_TAPO_USER))"
else ok "camera account: vigilcam / the setup code (in Tapo: camera > gear > Advanced Settings > Camera Account)"; fi

echo "== Always on"
for u in vigil-relay vigil-wifi-setup vigil-update.timer vigil-weekly-reboot.timer; do
  systemctl is-enabled -q $u 2>/dev/null && systemctl is-active -q $u && ok "$u" || bad "$u is not running and enabled: systemctl enable --now $u"
done
T=$(vcgencmd get_throttled 2>/dev/null | cut -d= -f2)
if [ -z "$T" ] || [ "$T" = "0x0" ]; then ok "power supply fine"
elif [ $(( T & 0x5 )) -ne 0 ]; then bad "power too low RIGHT NOW ($T): Wi-Fi drops like this. Use a 5 V 2.5 A supply and a short thick cable"
else warn "power dipped too low at some point since it started ($T), fine now. A 5 V 2.5 A supply avoids it"; fi
[ -f /etc/systemd/system.conf.d/vigil-watchdog.conf ] && [ -f /etc/NetworkManager/conf.d/vigil-wifi-powersave.conf ] \
  && ok "hardened: watchdog, logs in memory, Wi-Fi power saving off, programs restart forever" \
  || bad "not hardened yet: sudo bash $HERE/harden.sh"
rfkill list wifi 2>/dev/null | grep -q "blocked: yes" && bad "Wi-Fi is switched off (rfkill): sudo raspi-config nonint do_wifi_country US" || ok "Wi-Fi radio on"
C=$(raspi-config nonint get_wifi_country 2>/dev/null || iw reg get | awk '/country/{print $2; exit}' | tr -d :)
[ -n "$C" ] && [ "$C" != "00" ] && ok "Wi-Fi country: $C" || warn "Wi-Fi country not set: sudo raspi-config nonint do_wifi_country IN"

echo "== Help from home (Tailscale)"
if command -v tailscale >/dev/null && tailscale status >/dev/null 2>&1; then
  ok "Tailscale connected as $(tailscale ip -4 2>/dev/null | head -1)"
  python3 - "$(tailscale status --json 2>/dev/null)" <<'PY'
import json, sys, datetime
me = (json.loads(sys.argv[1] or "{}").get("Self") or {})
e = me.get("KeyExpiry")
if not e:
    print("  [ OK ]  Tailscale login never expires")
else:
    d = (datetime.datetime.fromisoformat(e.replace("Z", "+00:00")) - datetime.datetime.now(datetime.timezone.utc)).days
    print("  [WARN]  Tailscale login expires in %d days: admin page > this machine > ... > Disable key expiry" % d)
# BOX_TAG_V1: a box that is signed in as the owner could reach the owner's other computers if it were stolen
if "tag:vigil-box" in (me.get("Tags") or []):
    print("  [ OK ]  Tailscale: this box is walled off (tag:vigil-box)")
else:
    print("  [WARN]  Tailscale: this box is not walled off from your other computers. See docs/SECURITY.md, part 2")
PY
else bad "Tailscale not connected: sudo tailscale up"; fi

[ -f /etc/ssh/sshd_config.d/01-vigil.conf ] && ok "SSH: only known computers can log in" \
  || warn "SSH still takes a password from anyone on the same Wi-Fi: sudo bash $HERE/lock_ssh.sh"

echo "== Where it is going"
SAVED=$(nmcli -t -f NAME,TYPE connection show | awk -F: '$2=="802-11-wireless" && $1!="vigil-setup"{print $1}' | while read -r n; do nmcli -g 802-11-wireless.ssid connection show "$n"; done | tr '\n' ',' | sed 's/,$//')
ok "saved Wi-Fi: ${SAVED:-none}"
N=$(echo "$SAVED" | tr ',' '\n' | grep -c .)
[ "$N" -ge 2 ] && ok "a Wi-Fi besides this house is saved (works on arrival)" \
  || warn "only this house's Wi-Fi is saved. Ask the family for theirs and run: sudo bash $HERE/add_wifi.sh \"name\" \"password\""
echo "  [ -- ]  pack an Ethernet cable with the box: plugging it into their router needs no setup at all"
if [ -f /etc/NetworkManager/conf.d/vigil-cellular.conf ]; then   # CELLULAR_BACKUP_V1
  ok "cellular backup ready for a 4G dongle ($(bash "$HERE/add_cellular.sh" --status | grep -c 'dongle as network\|modem:') found now)"
else
  echo "  [ -- ]  optional: a 4G dongle as backup internet where Wi-Fi is unreliable: sudo bash $HERE/add_cellular.sh"
fi

echo "== Working right now"
ST=$(python3 -c "import json;d=json.load(open('/var/lib/vigil-relay/status.json'));print(d.get('state',''))" 2>/dev/null)
[ "$ST" = sending ] && ok "sending video to VIGIL" || warn "state: ${ST:-starting} (fine if no camera is plugged in here)"
[ -f $RES ] && grep -q "RESULT: setup Wi-Fi is UP" $RES && ok "hotspot test passed ($(head -1 $RES | cut -c14-))" \
  || warn "hotspot not tested on this box yet: sudo bash $0 --hotspot-test"

echo
if [ $BAD = 0 ] && [ $WARN = 0 ]; then echo "READY TO SHIP."
elif [ $BAD = 0 ]; then echo "Ready to ship once the $WARN warning(s) above are done or accepted."
else echo "NOT READY: $BAD problem(s) above."; fi
exit $BAD
