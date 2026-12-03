#!/bin/bash
# HARDEN_V1: keeps a VIGIL box running for years without anyone touching it. Safe to run any number
# of times; autoupdate.sh runs it after every update, so every box gets it by itself.
#
#   sudo bash /opt/vigil-src/relay/harden.sh          apply and print what it did
#
# What wears a Raspberry Pi box down or stops it, and the answer to each:
#   memory card worn out or damaged by power cuts -> far fewer writes: system logs kept in memory
#                                                    (capped), no swap file, repair the card at boot
#   Wi-Fi drops now and then                       -> Wi-Fi power saving off (a known cause on Pi 3)
#   the whole system freezes                       -> the Pi's hardware watchdog restarts it
#   a VIGIL program keeps crashing                 -> systemd restarts it forever, never gives up
set -uo pipefail
[ "$(id -u)" = 0 ] || { echo "Run with sudo."; exit 1; }
QUIET=""; [ "${1:-}" = "--auto" ] && QUIET=1
say() { [ -n "$QUIET" ] || echo "  $*"; }
CHANGED=""

put() {   # put FILE CONTENT: write only when different, so repeated runs change nothing
  local f=$1; shift
  if [ "$(cat "$f" 2>/dev/null)" != "$*" ]; then mkdir -p "$(dirname "$f")"; printf '%s\n' "$*" > "$f"; CHANGED="$CHANGED $f"; return 0; fi
  return 1
}

# 1. system logs in memory, at most 40 MB (the box's own rescue log stays on the card)
put /etc/systemd/journald.conf.d/vigil.conf "[Journal]
Storage=volatile
RuntimeMaxUse=40M" && { systemctl restart systemd-journald; say "system logs now kept in memory"; }

# 2. no swap file on the memory card (the relay needs little memory)
if systemctl is-enabled -q dphys-swapfile 2>/dev/null; then
  systemctl disable --now dphys-swapfile >/dev/null 2>&1; dphys-swapfile swapoff >/dev/null 2>&1; dphys-swapfile uninstall >/dev/null 2>&1
  say "swap file turned off"; CHANGED="$CHANGED swap"
fi

# 3. repair the memory card's file system at boot if a power cut left it unclean
for C in /boot/firmware/cmdline.txt /boot/cmdline.txt; do
  if [ -f "$C" ]; then
    grep -q "fsck.repair=yes" "$C" || { sed -i '1 s/$/ fsck.repair=yes/' "$C"; say "card repair at boot turned on"; CHANGED="$CHANGED fsck"; }
    break
  fi
done

# 4. Wi-Fi power saving off for every Wi-Fi the box joins
put /etc/NetworkManager/conf.d/vigil-wifi-powersave.conf "[connection]
wifi.powersave=2" && { nmcli general reload conf >/dev/null 2>&1 || true; say "Wi-Fi power saving off"; }
iw dev wlan0 set power_save off 2>/dev/null || true

# 5. the hardware watchdog: if the system freezes for 14 s, the Pi restarts itself
put /etc/systemd/system.conf.d/vigil-watchdog.conf "[Manager]
RuntimeWatchdogSec=14s
RebootWatchdogSec=2min" && { systemctl daemon-reexec; say "hardware watchdog on"; }

# 6. VIGIL's programs restart forever if they ever stop
for u in vigil-relay vigil-wifi-setup; do
  put /etc/systemd/system/$u.service.d/10-vigil-always.conf "[Unit]
StartLimitIntervalSec=0
[Service]
Restart=always
RestartSec=5" && RELOAD=1
done
[ -n "${RELOAD:-}" ] && { systemctl daemon-reload; say "VIGIL programs restart by themselves forever"; }

# 7. the clock syncs by itself (updates and the cloud need the right time)
timedatectl set-ntp true 2>/dev/null || true

if [ -z "$CHANGED" ] && [ -z "${RELOAD:-}" ]; then say "already hardened, nothing to change"; fi
exit 0
