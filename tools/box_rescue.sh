#!/bin/bash
# BOX_RESCUE_V1: run on the Mac, at home, next to a VIGIL box that is not online. It waits for
# the box's setup Wi-Fi, joins it, gives the box your home Wi-Fi, brings the Mac back home,
# then updates the box to the newest tested code and runs its ready-to-ship check.
# After the first run the box knows this Mac's key, so it asks only for the box's sudo password.
#
#   bash tools/box_rescue.sh 02          for vigil-home02 (or 01, 03 ...)
#
# You type: the setup code on the box's card, your home Wi-Fi name and password, and the box's
# password (the 'vigil' user) when ssh or sudo ask. Nothing is saved on the Mac except an ssh key.
set -uo pipefail
N=${1:?which box? for example: bash tools/box_rescue.sh 02}
BOX="vigil-home$N"; SETUP="VIGIL-home$N"; AP=10.42.0.1
IF=$(networksetup -listallhardwareports | awk '/Wi-Fi|AirPort/{getline; print $2; exit}')
SSHO="-o StrictHostKeyChecking=accept-new -o ConnectTimeout=8"
say() { printf "\n\033[1m%s\033[0m\n" "$*"; }
scan() { swift -e 'import CoreWLAN; for n in try! CWWiFiClient.shared().interface()!.scanForNetworks(withSSID: nil) { print(n.ssid ?? "-") }' 2>/dev/null | sort -u; }
online_host() {    # prints an address the box answers ssh on, if it is on the home network or Tailscale
  for h in "$BOX.local" "$(tailscale ip -4 "$BOX" 2>/dev/null | head -1)"; do
    [ -n "$h" ] && nc -z -G 3 "$h" 22 >/dev/null 2>&1 && { echo "$h"; return 0; }
  done; return 1
}
finish() {
  H=$1
  say "Updating $BOX and checking it (asks the box's password for sudo)"
  F=$(mktemp)
  cat > "$F" <<'FIN'
if ! getent hosts github.com >/dev/null; then
  echo "name lookup broken: using 1.1.1.1 and 8.8.8.8"
  C=$(nmcli -t -f NAME,DEVICE connection show --active | awk -F: '$2=="wlan0"{print $1; exit}')
  [ -n "$C" ] && nmcli connection modify "$C" ipv4.dns "1.1.1.1 8.8.8.8" ipv4.ignore-auto-dns yes && nmcli device reapply wlan0 2>/dev/null
  sleep 3
  getent hosts github.com >/dev/null || printf 'nameserver 1.1.1.1\nnameserver 8.8.8.8\n' > /etc/resolv.conf
fi
timedatectl set-ntp true 2>/dev/null
for i in $(seq 1 30); do timedatectl show -p NTPSynchronized --value 2>/dev/null | grep -q yes && break; sleep 2; done
echo "clock: $(date)"
for i in 1 2 3 4 5 6; do
  /opt/vigil-relay/autoupdate.sh
  grep -q ONLINE_FIRST_V1 /opt/vigil-relay/wifi_setup.py && break
  sleep 15
done
echo "code: $(cut -c1-7 /opt/vigil-relay/VERSION)"
if grep -q ONLINE_FIRST_V1 /opt/vigil-relay/wifi_setup.py; then systemctl restart vigil-wifi-setup
else systemctl stop vigil-wifi-setup; echo "update not in: Wi-Fi helper kept off so the box stays online; tell Claude"; fi
tail -4 /var/lib/vigil-relay/rescue.log 2>/dev/null
echo
[ -f /opt/vigil-src/relay/preflight.sh ] && bash /opt/vigil-src/relay/preflight.sh
FIN
  scp -q $SSHO "$F" "vigil@$H:/tmp/vigil_finish.sh"; rm -f "$F"
  ssh -t $SSHO "vigil@$H" "sudo bash /tmp/vigil_finish.sh; rm -f /tmp/vigil_finish.sh"
  exit 0
}

[ -f ~/.ssh/id_ed25519 ] || ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/id_ed25519

LOGS='echo "== power: $(vcgencmd get_throttled)"; echo "== rescue log"; sudo tail -25 /var/lib/vigil-relay/rescue.log; echo "== Wi-Fi helper"; sudo journalctl -u vigil-wifi-setup -n 30 --no-pager -o cat; echo "== Wi-Fi driver"; sudo dmesg | grep -iE "brcmf|voltage" | tail -8; echo "== code $(cut -c1-7 /opt/vigil-relay/VERSION)"'
if [ "${2:-}" = "--logs" ]; then     # what happened on the box: from your network, or by joining its setup Wi-Fi
  if H=$(online_host); then ssh -t $SSHO "vigil@$H" "$LOGS"; exit 0; fi
  read -rp "Setup code on the $BOX card: " CODE; CODE=$(printf %s "$CODE" | tr -cd 'A-Za-z0-9' | tr a-z A-Z)
  read -rp "Your home Wi-Fi name: " HOMEWIFI; read -rsp "Password of $HOMEWIFI: " HOMEPW; echo
  say "Waiting for $BOX (on your network) or $SETUP"
  for i in $(seq 1 75); do
    if H=$(online_host); then ssh -t $SSHO "vigil@$H" "$LOGS"; exit 0; fi
    if scan | grep -qx "$SETUP"; then
      networksetup -setairportnetwork "$IF" "$SETUP" "$CODE"
      for j in $(seq 1 15); do ping -c1 -t1 $AP >/dev/null 2>&1 && break; sleep 2; done
      ssh -t $SSHO "vigil@$AP" "$LOGS"
      networksetup -setairportnetwork "$IF" "$HOMEWIFI" "$HOMEPW"; exit 0
    fi
    printf "."; sleep 20
  done
  exit 1
fi

if H=$(online_host); then say "$BOX is already on your network at $H"; finish "$H"; fi

read -rp "Setup code on the $BOX card (like ABCD-1234): " CODE
CODE=$(printf %s "$CODE" | tr -cd 'A-Za-z0-9' | tr a-z A-Z)
[ ${#CODE} -ge 8 ] || CODE=vigilsetup
read -rp "Your home Wi-Fi name (exactly, the 2.4 GHz one if they differ): " HOMEWIFI
read -rsp "Password of $HOMEWIFI: " HOMEPW; echo

say "Waiting for $SETUP (up to 25 minutes; unplugging the box and plugging it back in can speed it up)"
for i in $(seq 1 75); do
  if scan | grep -qx "$SETUP"; then echo "found $SETUP"; break; fi
  if H=$(online_host); then say "$BOX came online by itself at $H"; finish "$H"; fi
  printf "."; sleep 20
  [ "$i" = 75 ] && { echo; echo "No $SETUP after 25 minutes. Tell Claude what the box's light is doing."; exit 1; }
done

say "Joining $SETUP"
# the card's code first; then 'vigilsetup', which a box uses when no setup code was saved on it
JOINED=""
for try in 1 2 3; do
  for PW in "$CODE" vigilsetup; do
    if ! networksetup -setairportnetwork "$IF" "$SETUP" "$PW" 2>&1 | grep -q .; then
      for i in $(seq 1 15); do ping -c1 -t1 $AP >/dev/null 2>&1 && break; sleep 2; done
      ping -c1 -t2 $AP >/dev/null 2>&1 && { JOINED="$PW"; break 2; }
    fi
  done
  echo "  not joined yet, trying again"; sleep 10
done
if [ -z "$JOINED" ]; then
  echo "Could not join $SETUP with the card's code or 'vigilsetup'."
  echo "Run this again right away (the network stays up about 5 minutes), and tell Claude if it fails again."
  networksetup -setairportnetwork "$IF" "$HOMEWIFI" "$HOMEPW"; exit 1
fi
[ "$JOINED" = vigilsetup ] && echo "  joined with 'vigilsetup': this box has no setup code saved; the check at the end will flag it"

say "Letting the box know this Mac (asks the box's password once)"
ssh-keygen -R $AP >/dev/null 2>&1
ssh-copy-id $SSHO "vigil@$AP" >/dev/null 2>&1 || ssh-copy-id $SSHO "vigil@$AP"

TMP=$(mktemp)
{
  printf 'SSID=%q\nPSK=%q\n' "$HOMEWIFI" "$HOMEPW"
  cat <<'R'
LOG=/var/lib/vigil-relay/rescue.log; mkdir -p /var/lib/vigil-relay
nmcli connection delete home >/dev/null 2>&1
nmcli connection add type wifi ifname wlan0 con-name home ssid "$SSID" wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$PSK" \
  connection.autoconnect yes connection.autoconnect-priority 20 connection.autoconnect-retries 0 802-11-wireless.powersave 2 >/dev/null \
  && echo "saved $SSID on the box" || { echo "could not save the Wi-Fi"; exit 1; }
cat > /tmp/vigil_switch.sh <<'S'
echo "== rescue $(date)"
systemctl stop vigil-wifi-setup
sleep 3
nmcli connection down vigil-setup; nmcli connection delete vigil-setup; rm -f /run/vigil-relay/setup-mode
for i in 1 2 3; do nmcli connection up home && break; sleep 10; done
for i in $(seq 1 30); do ping -c1 -W2 1.1.1.1 >/dev/null 2>&1 && break; sleep 4; done
if ping -c1 -W2 1.1.1.1 >/dev/null 2>&1; then
  echo "online"
  # some boxes came back with a broken name lookup (ping 1.1.1.1 works, github.com does not)
  if ! getent hosts github.com >/dev/null; then
    echo "name lookup broken: using 1.1.1.1 and 8.8.8.8"
    nmcli connection modify home ipv4.dns "1.1.1.1 8.8.8.8" ipv4.ignore-auto-dns yes
    nmcli device reapply wlan0 2>/dev/null
    sleep 3
    getent hosts github.com >/dev/null || printf 'nameserver 1.1.1.1\nnameserver 8.8.8.8\n' > /etc/resolv.conf
    getent hosts github.com >/dev/null && echo "name lookup works" || echo "name lookup STILL broken"
  fi
  # a box that was off for weeks starts with a wrong clock, and GitHub refuses it until the clock is set
  timedatectl set-ntp true 2>/dev/null
  for i in $(seq 1 30); do timedatectl show -p NTPSynchronized --value 2>/dev/null | grep -q yes && break; sleep 2; done
  echo "clock $(date)"
  # never restart the old Wi-Fi helper: it drops the Wi-Fi again when there is no camera account
  for i in $(seq 1 12); do
    /opt/vigil-relay/autoupdate.sh
    grep -q ONLINE_FIRST_V1 /opt/vigil-relay/wifi_setup.py && break
    echo "update not in yet; trying again in 20 s"; sleep 20
  done
else echo "NOT online: the Wi-Fi password may be wrong"; fi
if grep -q ONLINE_FIRST_V1 /opt/vigil-relay/wifi_setup.py; then systemctl start vigil-wifi-setup; echo "Wi-Fi helper back on (new code)"
else echo "Wi-Fi helper left off until the update is in (a reboot turns it back on)"; fi
echo "code $(cut -c1-7 /opt/vigil-relay/VERSION)"
S
nohup bash /tmp/vigil_switch.sh >>$LOG 2>&1 &
echo "the box is switching to $SSID now"
R
} > "$TMP"
scp -q $SSHO "$TMP" "vigil@$AP:/tmp/vigil_rescue.sh"; rm -f "$TMP"
say "Giving the box your Wi-Fi (asks the box's password for sudo)"
ssh -t $SSHO "vigil@$AP" "sudo bash /tmp/vigil_rescue.sh; rm -f /tmp/vigil_rescue.sh"

say "Back to $HOMEWIFI"
for i in 1 2 3 4 5 6; do
  sleep 5
  networksetup -setairportnetwork "$IF" "$HOMEWIFI" "$HOMEPW" 2>&1 | grep -q . || break   # silent = joined
done
say "Waiting for $BOX on your network (up to 4 minutes)"
for i in $(seq 1 48); do
  if H=$(online_host); then echo; echo "$BOX is online at $H; letting it finish updating itself (2 minutes)"; sleep 120
    H=$(online_host) || { echo "$BOX dropped off again. Run this again and tell Claude."; exit 1; }; finish "$H"; fi
  printf "."; sleep 5
done
echo; echo "$BOX did not come onto $HOMEWIFI. The password may be wrong: run this again in 15 minutes."
