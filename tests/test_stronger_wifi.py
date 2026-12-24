"""STRONGER_WIFI_V1: a box on a weak access point moves to a clearly stronger one of the same Wi-Fi, once, and
never bounces, never looks while the signal is fine, and never ends up without Wi-Fi."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "relay"))
import wifi_setup as w  # noqa: E402

FAR, NEAR, OTHER = "aa:aa:aa:aa:aa:01", "aa:aa:aa:aa:aa:02", "bb:bb:bb:bb:bb:03"
W = {}


def reset(dbm=-81, near=-55, up_ok=True, cable=False):
    W.update(ap=FAR, dbm=dbm, near=near, up_ok=up_ok, cable=cable, calls=[])
    w._ROAM.update(seen=[], look_at=0.0, wait=1800)


def sh(*c, timeout=30):
    c = " ".join(c)
    W["calls"].append(c)
    if c.endswith("wlan0 link"):
        return 0, "Connected to %s (on wlan0)\n\tSSID: Lals Home 2.4\n\tfreq: 2437\n\tsignal: %d dBm\n" % (W["ap"], W["dbm"])
    if c.endswith("wlan0 scan"):
        s = "BSS %s(on wlan0) -- associated\n\tsignal: %d.00 dBm\n\tSSID: Lals Home 2.4\n" % (FAR, W["dbm"])
        s += "BSS %s(on wlan0)\n\tsignal: -30.00 dBm\n\tSSID: The neighbors\n" % OTHER
        if W["near"]:
            s += "BSS %s(on wlan0)\n\tsignal: %d.00 dBm\n\tSSID: Lals Home 2.4\n" % (NEAR, W["near"])
        return 0, s
    if "TYPE,STATE" in c:
        return 0, "wifi:connected\n" + ("ethernet:connected\n" if W["cable"] else "")
    if "NAME,DEVICE" in c:
        return 0, "Lals\\: Home:wlan0\nlo:lo\n"
    if c.startswith("nmcli connection up"):
        if W["up_ok"]:
            W["ap"], W["dbm"] = NEAR, W["near"]
        return (0 if W["up_ok"] else 4), ""
    return 0, ""


w.sh = sh


def ticks(n, t=0.0):
    got = [w.stronger_wifi(t + 15 * i) for i in range(n)]
    return [g for g in got if g]


did = lambda what: [c for c in W["calls"] if what in c]
reset()
assert ticks(7) == [], "not before two minutes of weak signal"
reset()
assert ticks(400) == ["moved"] and did("connection up") == ["nmcli connection up Lals: Home ap " + NEAR], did("connection up")
reset(near=-72)
assert ticks(400) == [] and not did("connection up"), "only a little better is not worth a move"
assert len(did("scan")) == 3, len(did("scan"))                       # in 100 minutes: at 2, 32 and 92, then rarer
reset(near=None)
assert ticks(400) == []                                              # never to the neighbors, however strong
reset(dbm=-60)
assert ticks(400) == [] and not did("scan"), "a good signal is never disturbed"
reset(cable=True)
assert ticks(50) == [] and not did("scan")
reset(up_ok=False)
assert ticks(20) == ["stayed"] and did("device connect wlan0"), "back on whatever answers"
assert ticks(400, 300) == [], "and no second try for 6 hours"
print("ok")
