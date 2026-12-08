#!/bin/bash
# CELLULAR_BACKUP_V1: a USB 4G/LTE dongle as the box's backup internet, for places where the Wi-Fi
# drops, changes password or goes down with the power (a hospital, a flat with a weak router).
# The box always prefers Wi-Fi or a cable; the dongle carries the video only while they are down.
# Run at home, BEFORE the box travels (installing needs the internet):
#
#   sudo bash ~/VIGIL/relay/add_cellular.sh                 dongles that act like a network cable
#                                                         (most "HiLink" / plug-and-play 4G sticks)
#   sudo bash ~/VIGIL/relay/add_cellular.sh <apn>           modem-style dongles: give the SIM's APN
#                                                         (printed on the SIM pack; Jio: jionet,
#                                                         Airtel: airtelgprs.com, T-Mobile US: fast.t-mobile.com)
#   sudo bash ~/VIGIL/relay/add_cellular.sh --status        is a dongle there, is it online
#   sudo bash ~/VIGIL/relay/add_cellular.sh --remove
#
# Data use: VIGIL's video is about 0.4 to 1 GB a day per camera. Use a SIM plan with enough data,
# or one that only gets used during outages.
set -uo pipefail
[ "$(id -u)" = 0 ] || { echo "Run with sudo."; exit 1; }
CONF=/etc/NetworkManager/conf.d/vigil-cellular.conf
NAME=vigil-cellular

status() {
  echo "Cellular backup on this box:"
  local found=""
  for d in /sys/class/net/*; do
    drv=$(basename "$(readlink -f "$d/device/driver" 2>/dev/null)" 2>/dev/null)
    case "$drv" in cdc_ether|rndis_host|cdc_ncm|huawei_cdc_ncm|cdc_mbim|qmi_wwan)
      found=1; ip=$(ip -4 -o addr show "$(basename "$d")" | awk '{print $4}' | head -1)
      echo "  dongle as network:  $(basename "$d") ($drv) ${ip:-no address yet}";;
    esac
  done
  if command -v mmcli >/dev/null; then
    mmcli -L 2>/dev/null | grep -q Modem && { found=1; mmcli -L | sed 's/^/  modem: /'; }
  fi
  nmcli -t -f NAME,DEVICE connection show --active | grep -q "^$NAME:" && echo "  modem connection: up"
  [ -n "$found" ] || echo "  no dongle found (plug it into a USB port; it can take 30 s to appear)"
  echo "  route used now: $(ip route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<NF;i++) if($i=="dev") print $(i+1)}')"
}

case "${1:-}" in
  --status) status; exit 0;;
  --remove) nmcli connection delete "$NAME" >/dev/null 2>&1; rm -f "$CONF"; nmcli general reload conf >/dev/null 2>&1
            echo "Cellular backup removed."; exit 0;;
  -h|--help) sed -n 2,18p "$0"; exit 0;;
esac

# 1. Dongles that show up as a network cable: lowest priority, so Wi-Fi and real cables always win.
cat > "$CONF" <<'EOF'
[connection-vigil-usb-lte]
match-device=driver:cdc_ether,driver:rndis_host,driver:cdc_ncm,driver:huawei_cdc_ncm
ipv4.route-metric=900
ipv6.route-metric=900
EOF
nmcli general reload conf >/dev/null 2>&1 || systemctl reload NetworkManager
echo "Plug-and-play 4G dongles will be used only when Wi-Fi and cable are down."

# 2. Modem-style dongles need ModemManager and the SIM's APN.
if [ -n "${1:-}" ]; then
  APN="$1"
  if ! command -v mmcli >/dev/null; then
    echo "Installing ModemManager (needs the internet now)..."
    apt-get install -y modemmanager >/dev/null 2>&1 || { echo "Could not install ModemManager. Connect the box to the internet and try again."; exit 1; }
    systemctl enable --now ModemManager >/dev/null 2>&1
  fi
  nmcli connection delete "$NAME" >/dev/null 2>&1
  nmcli connection add type gsm ifname '*' con-name "$NAME" apn "$APN" \
    connection.autoconnect yes connection.autoconnect-retries 0 \
    ipv4.route-metric 900 ipv6.route-metric 900 >/dev/null \
    || { echo "Could not save the modem connection."; exit 1; }
  echo "Modem dongles with APN \"$APN\" will be used only when Wi-Fi and cable are down."
fi
status
