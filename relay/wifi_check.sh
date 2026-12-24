#!/bin/bash
# WIFI_CHECK_V1: why is this box's Wi-Fi weak, and what would fix it? Changes nothing.
#   sudo bash wifi_check.sh            about 40 seconds
# Run it where the box stands, then again in another spot, and compare the two "Signal" lines.
set -uo pipefail
IF=${VIGIL_WIFI_IF:-wlan0}
[ "$(id -u)" = 0 ] || [ -n "${VIGIL_TEST:-}" ] || { echo "Run with sudo:  sudo bash $0"; exit 1; }
link() { iw dev "$IF" link 2>/dev/null; }
L=$(link)
SSID=$(echo "$L" | sed -n 's/^[[:space:]]*SSID: //p'); BSS=$(echo "$L" | sed -n 's/^Connected to \([0-9a-f:]*\).*/\1/p')
FREQ=$(echo "$L" | sed -n 's/^[[:space:]]*freq: \([0-9]*\).*/\1/p')
[ -n "$SSID" ] || { echo "Not on Wi-Fi. (On a network cable, that is fine.)"; exit 1; }
GW=$(ip route show default dev "$IF" 2>/dev/null | awk '{print $3; exit}')
N=${VIGIL_SAMPLES:-20}
echo "Measuring '$SSID' for about $((N * 2)) seconds..."
S=""; for _ in $(seq "$N"); do S="$S $(link | sed -n 's/^[[:space:]]*signal: \(-*[0-9]*\).*/\1/p')"; [ -n "${VIGIL_TEST:-}" ] || sleep 1; done
P=$(ping -c "$N" -i 1 -W 2 "${GW:-192.168.1.1}" 2>/dev/null)
LOSS=$(echo "$P" | sed -n 's/.* \([0-9.]*\)% packet loss.*/\1/p' | cut -d. -f1); LOSS=${LOSS:-100}
AVG=$(echo "$P" | sed -n 's|.*= [0-9.]*/\([0-9.]*\)/.*|\1|p' | cut -d. -f1)
SCAN=$(iw dev "$IF" scan 2>/dev/null || iw dev "$IF" scan dump 2>/dev/null)
# shellcheck disable=SC2086
SCAN="$SCAN" python3 - "$SSID" "$BSS" "${FREQ:-0}" "$LOSS" "${AVG:-?}" "$(vcgencmd get_throttled 2>/dev/null | cut -d= -f2)" $S <<'PY'
import os, re, statistics, sys
ssid, bss, freq, loss, avg, thr = sys.argv[1:7]
loss, freq = int(loss), int(float(freq))
sig = [int(x) for x in sys.argv[7:]]
if not sig:
    sys.exit("Could not read the signal strength. Run it again.")
mid, worst = int(statistics.median(sig)), min(sig)
word = "strong" if mid >= -60 else "good" if mid >= -67 else "usable" if mid >= -75 else "weak" if mid >= -82 else "very weak"
print("\nSignal    %d dBm (%s), lowest %d" % (mid, word, worst))
print("Router    %d%% of messages lost, %s ms to answer" % (loss, avg))
aps, cur = [], None
for line in os.environ.get("SCAN", "").splitlines():
    m = re.match(r"BSS ([0-9a-f:]{17})", line)
    if m:
        cur = {"bss": m.group(1), "ssid": "", "sig": -100, "freq": 0}
        aps.append(cur)
    elif cur is not None:
        t = line.strip()
        if t.startswith("signal:"):
            cur["sig"] = int(float(t.split()[1]))
        elif t.startswith("freq:"):
            cur["freq"] = int(float(t.split()[1]))
        elif t.startswith("SSID:"):
            cur["ssid"] = t[5:].strip()
near = lambda a, b: abs(a - b) < 25 and a < 3000 and b < 3000
same = sorted((a for a in aps if a["ssid"] == ssid and a["bss"] != bss), key=lambda a: -a["sig"])
crowd = [a for a in aps if a["ssid"] != ssid and near(a["freq"], freq) and a["sig"] > -75]
do = []
if thr and re.fullmatch(r"0x[0-9a-f]+", thr) and int(thr, 16) & 0x10001:
    do.append("Weak power: the box's supply dips, and that alone makes Wi-Fi drop. Use a 5 V 2.5 A supply and a short, thick cable.")
better = [a for a in same if a["sig"] >= mid + 10]
if better:
    do.append("Your home has a closer Wi-Fi point (%s, %d dBm) but the box holds on to a far one. Unplug the box for 10 seconds, "
              "plug it back in, and run this again." % (better[0]["bss"], better[0]["sig"]))
if mid < -75:
    do.append("Too far or too many walls. Move the box 6 to 10 feet closer to the router, off the floor and out from behind a TV "
              "or metal. It does not have to be near its camera.")
    do.append("If it cannot move: plug a network cable from the router into the box, or put a Wi-Fi extender halfway.")
elif loss >= 5 and len(crowd) >= 3:
    do.append("%d neighbors share your router's channel. In the router's settings choose 2.4 GHz channel 1, 6 or 11, whichever is "
              "least used." % len(crowd))
elif loss >= 5:
    do.append("The signal is fine but messages get lost: restart the router, and keep the box away from a microwave or cordless phone.")
print("\nWhat to do" if do else "\nNothing to fix here.")
for i, d in enumerate(do, 1):
    print("  %d. %s" % (i, d))
sys.exit(1 if do else 0)
PY
