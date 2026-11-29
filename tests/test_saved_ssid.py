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
