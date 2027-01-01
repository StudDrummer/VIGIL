#!/bin/bash
# BOX_TAG_V1: what a thief holding this box could reach. It tries, from the box, to open a connection to every other
# computer on the owner's Tailscale network, on the ports that matter, and says what answered. Changes nothing.
#
#   bash /opt/vigil-src/relay/walled_off.sh
#
# "WALLED OFF" is what you want. See docs/SECURITY.md, part 2.
command -v tailscale >/dev/null || { echo "Tailscale is not on this box, so there is nothing it could reach that way."; exit 0; }
PEERS=$(tailscale status --json 2>/dev/null | python3 -c '
import json, sys
try:
    peers = (json.load(sys.stdin).get("Peer") or {}).values()
except ValueError:
    sys.exit(1)
for p in peers:
    ips = [i for i in p.get("TailscaleIPs") or [] if ":" not in i]
    if ips:
        print(ips[0], "on" if p.get("Online") else "off", (p.get("HostName") or "?").replace(" ", "-"))
') || { echo "Could not ask Tailscale. Is it connected?  sudo tailscale up"; exit 2; }
[ -n "$PEERS" ] || { echo "WALLED OFF: this box sees no other computer."; exit 0; }
# WALLED_FAST_V1: a blocked door answers nothing, so each one costs 3 s. All are tried at once, and it says it is working.
echo "Trying to reach your other computers from this box, about 5 seconds..."
ASLEEP=""; FOUND=$(mktemp); trap 'rm -f "$FOUND"' EXIT
while read -r ip state name; do
  [ "$state" = on ] || { ASLEEP="$ASLEEP $name"; continue; }
  for port in 22 80 443 445 5001 5900 8080; do
    ( timeout 3 bash -c "</dev/tcp/$ip/$port" 2>/dev/null && echo "  REACHABLE  $name, port $port" >> "$FOUND" ) &
  done
done <<< "$PEERS"
wait
sort "$FOUND"; OPEN=$(wc -l < "$FOUND" | tr -d ' ')
[ -z "$ASLEEP" ] || echo "  Not tried, because they are off right now:$ASLEEP"
if [ "$OPEN" = 0 ]; then echo "WALLED OFF: nothing answered this box."; else echo "NOT WALLED OFF: a stolen box could reach the $OPEN above. Do docs/SECURITY.md, part 2."; exit 1; fi
