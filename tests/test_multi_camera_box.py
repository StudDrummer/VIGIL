"""MULTI_CAM_V1 / SETUP_NOBOX_V1: one box carries several cameras, and a camera without a box says so.

The real box code (relay/vigil_relay.py) talks to the real gateway code; only the cameras, the network
and ffmpeg are stand-ins (a small process per camera that "sends" video)."""
import hashlib
import io
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
os.makedirs(os.path.join(TMP, "config"))


def cam(cid, home="Lals Home", **kw):
    s = {"id": cid, "name": cid, "home": home, "api_key": "k-" + cid, "ntfy_topic": "", "setup_code": ("CODE-%s" % cid[-2:] + "XX").upper(),
         "internal_url": "http://127.0.0.1:1", "relay_key_sha256": hashlib.sha256(("sp-" + cid).encode()).hexdigest(),
         "stream": {"stream_user": "cam_" + cid, "stream_pass": "sp-" + cid, "srt_passphrase": "srt-" + cid, "rtmp": "rtmp://x/" + cid}}
    s.update(kw)
    return s


jet = cam("home00", remote=True)
jet.pop("stream")
SITES = [jet, cam("home01"), cam("home02"), cam("home03", home=""), cam("home04"), cam("home05"), cam("other01", home="Else", setup_code="ELSE-01XX")]
json.dump({"sites": SITES}, open(os.path.join(TMP, "config", "sites.json"), "w"))
os.environ.update(VIGIL_CONFIG=os.path.join(TMP, "config"), VIGIL_DATA=os.path.join(TMP, "data"), VIGIL_WATCHDOG="0",
                  VIGIL_RELAY_STATE=os.path.join(TMP, "relay"))
sys.path.insert(0, os.path.join(HERE, "..", "cloud", "gateway"))
sys.path.insert(0, os.path.join(HERE, "..", "relay"))
import gateway as gw  # noqa: E402
gw._BOOT -= 100                 # not just after a restart of the cloud
import vigil_relay as vr  # noqa: E402

C = gw.app.test_client()


def signup(email, sites):
    tok = C.post("/auth/signup", json={"email": email, "password": "good password", "name": "A"}).json["token"]
    h = {"X-VIGIL-Key": tok}
    for s in sites:
        r = C.post("/auth/claim", json={"code": next(x for x in SITES if x["id"] == s)["setup_code"]}, headers=h)
        assert r.status_code == 200, r.json
    return h


ME = signup("a@example.com", ["home00", "home01", "home02", "home03", "home04", "home05"])
OTHER = signup("b@example.com", ["other01"])


def post(cid, state="no_camera", box=None, version=3, key=None):
    return C.post("/relay/%s/status" % cid, json={"state": state, "version": version, "box": box or cid, "wifi": "LalsT"},
                  headers={"X-Relay-Key": key or "sp-" + cid})


def status(cid, h=ME):
    return C.get("/auth/site/%s/relay" % cid, headers=h).json


def choose(cid, box, h=ME):
    return C.post("/auth/site/%s/relay/box" % cid, json={"box": box}, headers=h)


def test_camera_without_a_box_says_so():
    r = status("home00")
    assert r["no_box"] is True and r["box_online"] is False
    for what in ("open-setup", "locate", "wifi"):
        r = C.post("/auth/site/home00/relay/" + what, json={"ssid": "x"}, headers=ME)
        assert r.status_code == 409 and "no VIGIL box" in r.json["reason"], (what, r.json)
    assert "home00" not in gw._RELAY_CMD
    assert not status("home01").get("no_box")


def test_choosing_a_box():
    assert "home00" not in [b["box"] for b in status("home02")["boxes"]]          # no box there to share
    assert choose("home02", "home01").status_code == 409                          # not online
    post("home01", version=2)
    r = choose("home02", "home01")
    assert r.status_code == 409 and "updating" in r.json["reason"]                # old code cannot carry two
    post("home01", "sending")
    assert choose("home02", "other01").status_code == 403                         # someone else's box
    assert choose("home02", "home01", OTHER).status_code == 403                   # someone else's camera
    assert choose("home00", "home01").status_code == 409                          # the Jetson camera
    r = choose("home02", "home01")
    assert r.status_code == 200, r.json
    got = post("home01", "sending").json
    assert [c["id"] for c in got["cameras"]] == ["home02"] and got["standby"] is False
    assert got["cameras"][0]["stream_pass"] == "sp-home02" and got["cameras"][0]["setup_code"] == "CODE02XX"
    s = status("home02")
    assert s["box"] == "home01" and s["box_wifi_name"] == "VIGIL-home01" and s["own_box"] is False and s["box_online"]
    lst = {x["id"]: x for x in C.post("/auth/site/home01/settings", json={}, headers=ME).json["sites"]}
    assert lst["home02"]["box"] == "home01" and lst["home01"]["box"] == "home01" and lst["home00"]["no_box"]
    assert s["state"] is None                                                     # not looked for yet
    assert "cameras" not in post("home01", "sending", version=2).json             # an old box gets nothing new
    assert choose("home01", "home03").status_code == 409                          # no chains
    C.post("/auth/site/home02/relay/locate", headers=ME)
    assert post("home01", "sending").json["locate"] is True                       # "find this box" flashes the right one


def test_secrets_never_reach_an_app():
    for path in ("/auth/site/home02/relay", "/auth/me", "/auth/profile", "/auth/sites"):
        t = C.get(path, headers=ME).get_data(as_text=True)
        assert "sp-home" not in t and "srt-home" not in t, path
    assert post("home02", key="sp-home01").status_code == 403


def test_own_box_is_a_spare():
    assert post("home02", "no_camera").json["standby"] is False                   # nobody sends yet: it keeps trying
    post("home02", "sending", box="home01")
    assert post("home02", "sending").json["standby"] is True                      # carried: it stops sending
    assert status("home02")["state"] == "sending"
    gw._HOST_OK["home02"] -= 60
    gw._RELAY["home02"]["at"] -= 60                                               # the shared box goes quiet
    assert post("home02", "standby").json["standby"] is False                     # its own box takes over by itself
    post("home02", "sending")
    post("home02", "no_camera", box="home01")
    assert status("home02")["state"] == "sending"                                 # the box that sends wins
    post("home02", "sending", box="home01")


def test_limit_and_home():
    assert choose("home03", "home01").status_code == 200
    names = {s["id"]: s["home"] for s in C.post("/auth/site/home01/settings", json={}, headers=ME).json["sites"]}
    assert names["home03"] == "Lals Home"                                         # joins the box's home
    assert choose("home04", "home01").status_code == 200
    r = choose("home05", "home01")
    assert r.status_code == 409 and "4 cameras" in r.json["reason"]
    assert len(post("home01").json["cameras"]) == 3


def test_leaving():
    for c in ("home03", "home04"):
        assert choose(c, "").status_code == 200
    assert post("home03", "sending", box="home01").json["stop"] is True
    assert [c["id"] for c in post("home01").json["cameras"]] == ["home02"]


def test_busy_database_never_stops_a_camera():
    keep = gw.db
    calls = {"n": 0}

    class Busy:
        def execute(self, q, *a):
            if "site_prefs" in q:
                calls["n"] += 1
                raise gw.sqlite3.OperationalError("database is locked")
            return keep().execute(q, *a)

        def commit(self):
            keep().commit()
    gw.db = lambda: Busy()
    try:
        a, b = post("home01").json, post("home02", "sending", box="home01").json
    finally:
        gw.db = keep
    assert calls["n"] and "cameras" not in a and "stop" not in b


# ------------------------------------------------------------- the box itself
def test_box_carries_two_cameras_for_real():
    log = os.path.join(TMP, "sent.log")
    fake = os.path.join(TMP, "ff.py")
    open(fake, "w").write("import sys, time\nopen(%r, 'a').write(sys.argv[1] + ' ' + sys.argv[2] + '\\n')\n"
                          "for i in range(10**6):\n    print('total_size=%%d' %% (i * 1000), flush=True)\n    time.sleep(0.2)\n" % log)
    env = {"VIGIL_CAMERA_ID": "home01", "VIGIL_CLOUD_HOST": "cloud", "VIGIL_STREAM_USER": "cam_home01",
           "VIGIL_STREAM_PASS": "sp-home01", "VIGIL_SRT_PASSPHRASE": "srt-home01", "VIGIL_TAPO_USER": "vigilcam",
           "VIGIL_TAPO_PASS": "CODE01XX", "VIGIL_TAPO_MAC": "aa:bb"}
    vr.load_env = lambda: dict(env)
    cams = {"CODE01XX": "10.0.0.1", "CODE02XX": "10.0.0.2"}                        # which account opens which camera
    vr.find_camera = lambda cfg: (cams.get(cfg["VIGIL_TAPO_PASS"]), {})
    vr.internet_ok = lambda cfg: True
    vr.wifi_info = lambda: ("LalsT", -45)
    vr.ffmpeg_cmd = lambda cfg, ip, mode: [sys.executable, fake, cfg["VIGIL_CAMERA_ID"], ip]
    vr.EXTRA_CHECK_S = 0.2
    online = {"on": True}

    def urlopen(req, timeout=0, **k):
        if not online["on"]:
            raise OSError("no internet")
        r = C.post(req.full_url.split("cloud", 1)[1], data=req.data, headers=dict(req.header_items()))
        assert r.status_code == 200, r.data
        return io.BytesIO(r.data)
    import threading
    import urllib.request
    urllib.request.urlopen = urlopen
    gw._RELAY.clear(), gw._RELAY_OWN.clear()
    light = vr.Light()
    threading.Thread(target=vr.run_extras, args=(light,), daemon=True).start()
    threading.Thread(target=vr.run_camera, args=(vr.load_env, vr.CamLight(light, "home01")), daemon=True).start()

    def wait(f, t=25):
        end = time.time() + t
        while time.time() < end:
            if f():
                return True
            time.sleep(0.1)
        return False
    sending = lambda c: (gw._RELAY.get(c) or {}).get("state") == "sending"         # noqa: E731
    assert wait(lambda: sending("home01") and sending("home02")), (gw._RELAY, vr._EXTRA)
    assert set(open(log).read().split("\n")) >= {"home01 10.0.0.1", "home02 10.0.0.2"}   # each its own camera
    assert light.state == "ok" and status("home02")["camera"] == "10.0.0.2"
    assert vr.extra_cfg("home02").get("VIGIL_TAPO_MAC") is None                    # never the other camera's address
    assert oct(os.stat(vr.EXTRA_FILE).st_mode)[-3:] == "600"
    # its second camera is unplugged: the first keeps sending, the light says something is wrong
    n = open(log).read().count("home01")
    cams.pop("CODE02XX")
    os.system("pkill -f '%s home02'" % fake)
    assert wait(lambda: light.state == "no_camera")
    time.sleep(1)
    assert open(log).read().count("home01") == n and vr._IN_USE == {"home01": "10.0.0.1"}   # never even restarted
    # power cut with the internet down: the list is still on the box
    vr._EXTRA["list"] = []
    vr.load_extra()
    assert [c["id"] for c in vr._EXTRA["list"]] == ["home02"]
    # taken off this box in the app
    cams["CODE02XX"] = "10.0.0.2"
    choose("home02", "")
    assert wait(lambda: vr._EXTRA["list"] == [] and light.state == "ok"), (vr._EXTRA, light._cams)
    assert open(log).read().count("home01") == n
    os.system("pkill -f '%s'" % fake)


def test_bad_list_from_the_cloud_is_ignored():
    good = {"id": "home02", "stream_user": "u", "stream_pass": "p", "srt_passphrase": "s", "setup_code": "ABCD-1234"}
    assert vr.valid_extra(None) == [] and vr.valid_extra("x") == [] and vr.valid_extra([None, 3, {}]) == []
    for k, v in (("id", "../../etc/passwd"), ("stream_pass", "a&b c"), ("setup_code", "123"), ("srt_passphrase", None)):
        assert vr.valid_extra([dict(good, **{k: v})]) == [], k
    assert len(vr.valid_extra([dict(good, id="c%d" % i) for i in range(9)])) == vr.MAX_EXTRA
    assert len(vr.valid_extra([good, good])) == 1


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f()
            print("ok", n)
