"""SAVED_SSID_V1: a saved Wi-Fi whose entry is named differently from the network itself
("preconfigured" from Raspberry Pi Imager) still counts as in range when its network is seen."""
import os
import sys
import tempfile

d = tempfile.mkdtemp()
env = os.path.join(d, "vigil-relay.env")
open(env, "w").write("VIGIL_CAMERA_ID=home01\nVIGIL_SETUP_CODE=K7Q2-M9XD\n")
os.environ["VIGIL_RELAY_ENV"] = env
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "relay"))
import wifi_setup as ws  # noqa: E402

VISIBLE = ["LalsT", "Neighbour"]


def fake_sh(*cmd, timeout=30):
    if cmd[:4] == ("nmcli", "-t", "-f", "NAME,TYPE"):
        return 0, "preconfigured:802-11-wireless\nvigil-setup:802-11-wireless\n"
    if cmd[:3] == ("nmcli", "-g", "802-11-wireless.ssid"):
        return 0, {"preconfigured": "LalsT\n"}.get(cmd[-1], "")
    if cmd[:4] == ("nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY"):
        return 0, "".join("%s:70:WPA2\n" % n for n in VISIBLE)
    return 0, ""


ws.sh = fake_sh
assert ws.known_wifi() == ["preconfigured"]
assert ws.saved_visible(), "the saved network is in range under its real name"
VISIBLE[:] = ["Neighbour"]
assert not ws.saved_visible()
print("ALL PASS")

# DNS_FIX_V1: names do not resolve while online -> 1.1.1.1 / 8.8.8.8 on the active Wi-Fi
import socket  # noqa: E402
calls = []
ws.sh = lambda *c, timeout=30: (calls.append(c) or (0, "home:wlan0\nlo:lo\n" if c[:3] == ("nmcli", "-t", "-f") else ""))
real = socket.getaddrinfo
socket.getaddrinfo = lambda *a, **k: (_ for _ in ()).throw(OSError("no dns"))
try:
    assert ws.ensure_dns(10_000) == "dns fixed"
    assert ("nmcli", "connection", "modify", "home", "ipv4.dns", "1.1.1.1 8.8.8.8", "ipv4.ignore-auto-dns", "yes") in calls
    assert ws.ensure_dns(10_100) is None, "checked at most every 10 minutes"
finally:
    socket.getaddrinfo = real
print("DNS PASS")

# WIFI_FROM_APP_V1: a Wi-Fi the app sent through the cloud is saved by the box, then the file is gone
import json, tempfile as _t  # noqa: E402
ws.ADD_WIFI_FILE = os.path.join(_t.mkdtemp(), "add-wifi.json")
json.dump([{"ssid": "Hospital", "password": "ward-7-guest"}], open(ws.ADD_WIFI_FILE, "w"))
calls.clear()
ws.sh = lambda *c, timeout=30: (calls.append(c) or (0, ""))
assert ws.take_wifi_from_app() == 1 and not os.path.exists(ws.ADD_WIFI_FILE)
add = next(c for c in calls if c[:3] == ("nmcli", "connection", "add"))
assert "Hospital" in add and "ward-7-guest" in add and "wlan0" in add
assert ws.take_wifi_from_app() == 0
print("WIFI FROM APP PASS")
