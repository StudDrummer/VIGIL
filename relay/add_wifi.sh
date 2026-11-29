#!/bin/bash
# ADD_WIFI_V1: save a home's Wi-Fi on the box BEFORE it travels, so it works the moment it is
# plugged in there, with no setup at all. Saved networks stay saved; the box joins whichever is
# in range. Does not disconnect the Wi-Fi it is on now (safe over SSH).
#
#   sudo bash ~/VIGIL/relay/add_wifi.sh "Their Wi-Fi name" "their password"
#   sudo bash ~/VIGIL/relay/add_wifi.sh --list
#   sudo bash ~/VIGIL/relay/add_wifi.sh --remove "Their Wi-Fi name"
set -uo pipefail
[ "$(id -u)" = 0 ] || { echo "Run with sudo."; exit 1; }
list() {
  echo "Saved Wi-Fi on this box:"
  nmcli -t -f NAME,TYPE connection show | awk -F: '$2=="802-11-wireless" && $1!="vigil-setup"{print $1}' | while read -r n; do
    printf "  %-28s network name: %s\n" "$n" "$(nmcli -g 802-11-wireless.ssid connection show "$n")"
  done
}
case "${1:-}" in
  ""|-h|--help) sed -n 2,9p "$0"; exit 0;;
  --list) list; exit 0;;
  --remove) : "${2:?name the Wi-Fi to remove}"; nmcli connection delete "vigil-wifi-$2" >/dev/null 2>&1 || nmcli connection delete "$2"; list; exit 0;;
esac
SSID="$1"; PW="${2:-}"
[ ${#PW} -ge 8 ] || [ -z "$PW" ] || { echo "A Wi-Fi password has at least 8 characters. Check it and try again."; exit 1; }
NAME="vigil-wifi-$SSID"
nmcli connection delete "$NAME" >/dev/null 2>&1
if [ -n "$PW" ]; then
  nmcli connection add type wifi ifname wlan0 con-name "$NAME" ssid "$SSID" \
    wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$PW" \
    connection.autoconnect yes connection.autoconnect-priority 10 connection.autoconnect-retries 0 \
    802-11-wireless.powersave 2 >/dev/null || { echo "Could not save it."; exit 1; }
else
  nmcli connection add type wifi ifname wlan0 con-name "$NAME" ssid "$SSID" \
    connection.autoconnect yes connection.autoconnect-priority 10 connection.autoconnect-retries 0 >/dev/null || { echo "Could not save it."; exit 1; }
fi
echo "Saved \"$SSID\". The box joins it by itself wherever it is in range."
if nmcli -t -f SSID,FREQ dev wifi list 2>/dev/null | grep -q "^$SSID:5"; then
  echo "Note: \"$SSID\" is visible here only on 5 GHz. A Raspberry Pi 3 B uses 2.4 GHz only."
fi
list
