"""ALWAYS_ON_V1: the relay box repairs its own connection and never strands
itself in setup mode after a hiccup."""
import os
import sys
import tempfile

d = tempfile.mkdtemp()
env = os.path.join(d, "vigil-relay.env")
with open(env, "w") as f:
    f.write("VIGIL_CAMERA_ID=home01\nVIGIL_SETUP_CODE=K7Q2-M9XD\nVIGIL_TAPO_USER=vigil\nVIGIL_TAPO_PASS=x\n")
os.environ["VIGIL_RELAY_ENV"] = env
os.environ["VIGIL_LAST_REBOOT"] = os.path.join(d, "last_reboot")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "relay"))
import wifi_setup as ws  # noqa: E402

W = {"assoc": True, "internet": True, "gateway": True, "saved": ["LalsT"], "visible": ["LalsT"], "clients": 0}
calls = []


def fake_sh(*cmd, timeout=30):
    calls.append(cmd)
    if cmd[:4] == ("nmcli", "-t", "-f", "TYPE,STATE"):
        return 0, ("wifi:connected\n" if W["assoc"] else "wifi:disconnected\n") + \
            ("ethernet:connected\n" if W.get("eth") else "ethernet:unavailable\n")
    if cmd[:4] == ("nmcli", "-t", "-f", "NAME,TYPE"):
        return 0, "".join("%s:802-11-wireless\n" % n for n in W["saved"])
    if cmd[0] == "ping":
        tgt = cmd[-1]
        if tgt in ("1.1.1.1", "8.8.8.8"):
            return (0 if (W["assoc"] or W.get("eth")) and W["internet"] else 1), ""
        return (0 if (W["assoc"] or W.get("eth")) and W["gateway"] else 1), ""
    if cmd[:3] == ("ip", "route", "show"):
        return 0, "default via 192.168.12.1 dev wlan0"
    if cmd[:4] == ("nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY"):
        return 0, "".join("%s:70:WPA2\n" % n for n in W["visible"])
    if cmd[:6] == ("nmcli", "-t", "-f", "NAME", "connection", "show"):
        return 0, "vigil-setup\n" if (os.path.exists(ws.FLAG) and not W.get("hotspot_dead")) else "LalsT\n"
    if cmd[:4] == ("iw", "dev", "wlan0", "station"):
        return 0, "Station aa:bb\n" * W["clients"]
    return 0, ""


ws.sh = fake_sh
ws.time = type("T", (), {"sleep": staticmethod(lambda s: None), "time": staticmethod(lambda: 0)})
ws.FLAG = os.path.join(d, "setup-mode")


def did(prefix):
    return [c for c in calls if c[:len(prefix)] == prefix]


def reset():
    calls.clear()
    ws.NET.update(offline_since=None, level=0, hotspot_since=None, gone_checked=False, local_since=None,
                  forced_until=0.0, ever_online=False, cant_join=False)
    ws.NET["retries_fixed"].clear()
    W.update(assoc=True, internet=True, gateway=True, saved=["LalsT"], visible=["LalsT"], clients=0, eth=False, hotspot_dead=False)
    if os.path.exists(ws.FLAG):
        os.remove(ws.FLAG)


def test_online_and_retry_forever():
    reset()
    assert ws.tick(1000) == "internet"
    mod = did(("nmcli", "connection", "modify", "LalsT"))
    assert mod and "connection.autoconnect-retries" in mod[0] and mod[0][mod[0].index("connection.autoconnect-retries") + 1] == "0"


def test_internet_outage_is_not_the_box():
    reset()
    assert ws.tick(990) == "internet"              # it was working
    W.update(internet=False)                       # router fine, ISP down
    for t in range(0, 3600, 15):
        assert ws.tick(1000 + t) == "local"
    assert not did(("systemctl", "reboot")) and not did(("modprobe",)) and not os.path.exists(ws.FLAG)


def test_wifi_down_escalates_then_reboots_once():
    reset()
    W.update(assoc=False)
    got = [ws.tick(t) for t in range(1000, 1000 + 660, 15)]
    assert got.index("reconnect") < got.index("radio restarted") < got.index("driver reloaded") < got.index("reboot")
    assert got.count("reboot") == 1 and not os.path.exists(ws.FLAG)
    # it rebooted 1 minute ago and is still down: repairs repeat, no second reboot for 20 minutes
    ws.NET.update(offline_since=None, level=0)
    got = [ws.tick(t) for t in range(1700, 1700 + 900, 15)]
    # STAY_CONNECTED_V1: still in range but not let in after the reboot: password changed -> setup Wi-Fi
    assert "reboot" not in got and "driver reloaded" in got and "setup: cannot join saved wifi" in got
    assert ws.NET["cant_join"]
    ws.hotspot_off()
    W.update(assoc=True)
    assert ws.tick(2700) == "internet" and ws.NET["level"] == 0 and not ws.NET["cant_join"]


def test_password_changed_setup_comes_back_fast():
    """STAY_CONNECTED_V1: once the box knows the saved Wi-Fi will not let it in, each look for it
    is short and the setup Wi-Fi is back within about 2 minutes."""
    reset()
    W.update(assoc=False)
    ws.NET.update(cant_join=True)
    got = [ws.tick(t) for t in range(1000, 1000 + 120, 15)]
    assert "setup: still cannot join" in got, got
    assert got.index("setup: still cannot join") <= 7


def test_never_stranded_in_setup_after_a_hiccup():
    reset()
    W.update(assoc=False)
    got = [ws.tick(t) for t in range(1000, 1000 + 300, 15)]
    assert not any(g.startswith("setup") for g in got) and not os.path.exists(ws.FLAG)


def test_moved_house_opens_setup_then_keeps_looking():
    reset()
    open(os.environ["VIGIL_LAST_REBOOT"], "w").write("0")
    W.update(assoc=False, visible=["Neighbour"])
    got = [ws.tick(t) for t in range(10000, 10000 + 660, 15)]
    # FAST_SETUP_V1: one minute, not ten, when none of the saved Wi-Fi is in range
    assert got.index("setup: saved wifi not in range") <= 5 and os.path.exists(ws.FLAG), got
    ws.NET["hotspot_since"] = 20000
    W.update(clients=1)                            # someone is setting it up: stay
    assert ws.tick(20700) == "hotspot"
    W.update(clients=0)
    assert ws.tick(20200) == "hotspot"             # stays up 4 minutes at a time
    assert ws.tick(20300) == "left hotspot to look for saved Wi-Fi" and not os.path.exists(ws.FLAG)
    # still not in range: the setup Wi-Fi is back about 20 s later
    got = [ws.tick(t) for t in range(20315, 20400, 15)]
    assert "setup: saved wifi not in range" in got, got


def test_setup_needed():
    reset()
    W.update(saved=[])
    assert ws.tick(1000) == "setup: no wifi" and os.path.exists(ws.FLAG)
    assert ws.tick(1015) == "hotspot"


def test_cable_only_needs_no_wifi():
    """ETHERNET_V1: a box on a network cable with no Wi-Fi saved just works."""
    reset()
    W.update(saved=[], assoc=False, eth=True)
    got = [ws.tick(t) for t in range(1000, 1000 + 900, 15)]
    assert set(got) == {"internet"}, set(got)
    assert not os.path.exists(ws.FLAG) and not did(("modprobe",)) and not did(("systemctl", "reboot"))


def test_cable_box_leaves_setup_hotspot():
    reset()
    W.update(saved=[], assoc=False, eth=True)
    open(ws.FLAG, "w").close(); ws.NET["hotspot_since"] = 1000
    assert ws.tick(1700) == "left hotspot to look for saved Wi-Fi" and not os.path.exists(ws.FLAG)
    assert ws.tick(1715) == "internet"


def test_failed_hotspot_is_opened_again():
    """HOTSPOT_CHECK_V1: the setup Wi-Fi flag is set but the hotspot never came up."""
    reset()
    W.update(saved=[])
    assert ws.tick(1000) == "setup: no wifi"
    W.update(hotspot_dead=True)
    assert ws.tick(1015) == "hotspot reopened" and os.path.exists(ws.FLAG)
    W.update(hotspot_dead=False)
    assert ws.tick(1030) == "hotspot"


def test_asked_from_the_app():
    """OPEN_SETUP_V1: a working box opens its setup Wi-Fi when the owner asks, and keeps it up 15 minutes."""
    reset()
    ws.OPEN_SETUP_FLAG = os.path.join(d, "open-setup")
    assert ws.tick(1000) == "internet"
    open(ws.OPEN_SETUP_FLAG, "w").close()
    assert ws.tick(1015) == "setup: asked from the app" and os.path.exists(ws.FLAG)
    assert not os.path.exists(ws.OPEN_SETUP_FLAG)
    ws.NET["hotspot_since"] = 1015                 # (the test clock does not reach open_setup)
    assert ws.tick(1015 + 700) == "hotspot"                 # past the usual 10 minutes: still up
    assert ws.tick(1015 + 901) == "left hotspot to look for saved Wi-Fi"


def test_wrong_network_offers_setup():
    """Joined a Wi-Fi that never reaches the internet (guest network): setup opens after 15 minutes."""
    reset()
    W.update(internet=False)
    got = [ws.tick(t) for t in range(1000, 1000 + 960, 15)]
    assert "setup: no internet" in got and got.index("setup: no internet") >= 59, got


def test_saved_wifi_in_range_gets_repairs_not_setup():
    reset()
    W.update(assoc=False)                           # saved Wi-Fi visible, just not connected
    got = [ws.tick(t) for t in range(1000, 1000 + 300, 15)]
    assert not any(g.startswith("setup") for g in got)


def test_online_without_camera_account_stays_online():
    """ONLINE_FIRST_V1: no camera account yet, but online: stay online (updates, Tailscale)."""
    reset()
    real = ws.has_camera_account
    ws.has_camera_account = lambda cfg=None: False
    try:
        got = [ws.tick(t) for t in range(1000, 1000 + 600, 15)]
        assert set(got) == {"internet (no camera account yet)"}, set(got)
        assert not os.path.exists(ws.FLAG)
        # offline and no camera account: setup Wi-Fi as before
        reset(); W.update(assoc=False, visible=[])
        got = [ws.tick(t) for t in range(1000, 1000 + 60, 15)]
        assert "setup: no camera account" in got, got
        ws.NET["hotspot_since"] = 1045                   # the test clock: open_setup stamps real time
        # the hotspot steps aside after 10 minutes to try the saved Wi-Fi, account or not
        got = [ws.tick(t) for t in range(1060, 1060 + 700, 15)]
        assert "left hotspot to look for saved Wi-Fi" in got, got
    finally:
        ws.has_camera_account = real


def test_parked_phone_does_not_keep_the_box_off_wifi():
    """PARKED_PHONE_V1: a phone that joined the setup Wi-Fi and was then forgotten there (its owner went on with
    something else) kept the box off the home Wi-Fi, and its cameras blind, for as long as it stayed in range."""
    def run(using):
        reset()
        W["clients"] = 1
        ws.NET["hotspot_since"], ws.NET["setup_used"] = 1000, None
        open(ws.FLAG, "w").close()
        got = []
        for t in range(1015, 1000 + 3600, 15):
            if using:
                ws.NET["setup_used"] = t
            got.append(ws.tick(t))
        return got
    got = run(False)
    assert set(got[:100]) == {"hotspot"}, got[:100]                      # 25 minutes: time to finish setting up
    assert "left hotspot to look for saved Wi-Fi" in got[100:125] and got[-1] == "internet", got[100:]
    assert set(run(True)) == {"hotspot"}                                 # the setup page is in use: it stays
    os.remove(ws.FLAG)
    reset()
    W.update(saved=[], clients=1)                                        # nothing saved: nowhere to go back to
    ws.NET["hotspot_since"], ws.NET["setup_used"] = 1000, None
    open(ws.FLAG, "w").close()
    assert ws.tick(9000) == "hotspot"
    os.remove(ws.FLAG)


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
