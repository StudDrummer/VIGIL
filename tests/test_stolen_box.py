"""BOX_KEY_V1, SINGLE_USE_CODE_V1, SENSOR_KEY_V1, OWN_VIDEO_ONLY_V1, LOST_BOX_V1, REVOKE_LIVE_V1.

These tests play a stranger who holds a VIGIL box, has read everything on its memory card and on its printed card,
and tries to get into VIGIL. The gateway, vigilctl and box code are the real ones; one small stand-in server plays
the cameras."""
import argparse
import contextlib
import hashlib
import io
import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
CONF = os.path.join(TMP, "config")
os.makedirs(CONF)
EVENTS = []


class Cam(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_GET(self):
        self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
        try:
            for _ in range(200):
                self.wfile.write(b"x" * 16384); self.wfile.flush(); time.sleep(0.05)
        except OSError:
            pass

    def do_POST(self):
        EVENTS.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(b'{"status":"ok"}')


srv = ThreadingHTTPServer(("127.0.0.1", 0), Cam)
threading.Thread(target=srv.serve_forever, daemon=True).start()
sha = lambda x: hashlib.sha256(x.encode()).hexdigest()


def cam(cid, home):
    return {"id": cid, "name": cid, "home": home, "api_key": "k", "ntfy_topic": "", "setup_code": "CARD-%s" % cid[-4:].upper().rjust(4, "X"),
            "internal_url": "http://127.0.0.1:%d" % srv.server_port, "relay_key_sha256": sha("sp-" + cid), "sensor_key_sha256": sha("sensor-" + cid),
            "stream": {"stream_user": "u", "stream_pass": "sp-" + cid, "srt_passphrase": "srt-" + cid, "rtmp": "rtmp://x/" + cid}}


json.dump({"sites": [cam("home01", "Flat"), cam("home02", "Flat"), cam("home03", "Else")]}, open(os.path.join(CONF, "sites.json"), "w"))
os.environ.update(VIGIL_CONFIG=CONF, VIGIL_DATA=os.path.join(TMP, "data"), VIGIL_WATCHDOG="0", VIGIL_RELAY_STATE=os.path.join(TMP, "relay"))
sys.path[:0] = [os.path.join(HERE, "..", "cloud", "gateway"), os.path.join(HERE, "..", "cloud"), os.path.join(HERE, "..", "relay")]
import gateway as gw  # noqa: E402
import vigil_relay as vr  # noqa: E402

C = gw.app.test_client()
MAIL = []
gw.send_email = lambda to, subject, body, wait=False: MAIL.append((to, subject, body))
gw.send_apns = lambda *a, **k: 0
code_of = {c["id"]: c["setup_code"] for c in json.load(open(os.path.join(CONF, "sites.json")))["sites"]}
KEY = {c: c[-1] * 64 for c in code_of}            # each real box's own key


def signup(name):
    r = C.post("/auth/signup", json={"email": name + "@example.com", "password": "good password", "name": name})
    return {"X-VIGIL-Key": r.json["token"]}


claim = lambda h, code: C.post("/auth/claim", json={"code": code}, headers=h)
invite = lambda h, cid="home01", **kw: C.post("/auth/site/%s/invites" % cid, json=kw, headers=h)
sees = lambda h: sorted(s["id"] for s in C.get("/auth/me", headers=h).json["sites"])


def report(cid, key=None, stream=None, **body):
    h = {"X-Relay-Key": stream or "sp-" + cid}
    if key:
        h["X-Box-Key"] = key
    return C.post("/relay/%s/status" % cid, json={"state": "sending", "version": 3, **body}, headers=h)


def query(sql, *a):
    c = sqlite3.connect(gw.DB_PATH)
    try:
        r = c.execute(sql, a).fetchall(); c.commit()
        return r
    finally:
        c.close()


OWNER, MOM, THIEF, OTHER = signup("owner"), signup("mom"), signup("thief"), signup("other")
for c_ in ("home01", "home02"):
    assert claim(OWNER, code_of[c_]).json["role"] == "owner"
assert claim(OTHER, code_of["home03"]).json["role"] == "owner"


def test_the_card_opens_nothing_a_second_time():
    r = claim(THIEF, code_of["home01"])
    assert r.status_code == 409 and "Invite family" in r.json["reason"] and sees(THIEF) == []
    assert claim(OWNER, code_of["home01"]).status_code == 200                      # typing it again does no harm
    query("DELETE FROM grants WHERE site_id='home03'")                             # even when nobody is left in the home
    assert claim(THIEF, code_of["home03"]).status_code == 409 and sees(THIEF) == []
    uid = query("SELECT id FROM users WHERE email='other@example.com'")[0][0]
    query("INSERT INTO grants VALUES (?,'home03','owner')", uid)
    query("DELETE FROM login_fail")


def test_invites():
    code = invite(OWNER).json["code"]
    assert len(code) == 9 and code[4] == "-"
    assert code.replace("-", "") not in str(query("SELECT * FROM invites"))        # a stolen database holds no codes
    assert invite(THIEF).status_code == 403 and C.get("/auth/site/home01/invites", headers=THIEF).status_code == 403
    assert claim(MOM, code.lower().replace("-", " ")).json["role"] == "caregiver" and sees(MOM) == ["home01"]
    assert any(to == "owner@example.com" and "mom joined" in s for to, s, _ in MAIL)
    assert claim(THIEF, code).status_code == 404                                   # used
    assert invite(MOM).status_code == 403                                          # family cannot invite, only the owner
    # the whole home, but never a home that is not theirs
    r = invite(OWNER, home=True).json
    assert len(r["rooms"]) == 2, r
    assert claim(MOM, r["code"]).status_code == 200 and sees(MOM) == ["home01", "home02"]
    # expired, cancelled
    code = invite(OWNER).json["code"]
    query("UPDATE invites SET expires=? WHERE used_at IS NULL", time.time() - 1)
    assert claim(THIEF, code).status_code == 404
    code = invite(OWNER).json["code"]
    assert len(C.get("/auth/site/home01/invites", headers=OWNER).json["invites"]) == 1
    assert C.post("/auth/site/home01/invites/cancel", headers=THIEF).status_code == 403
    assert C.post("/auth/site/home01/invites/cancel", headers=OWNER).json["cancelled"] == 1
    assert claim(THIEF, code).status_code == 404 and sees(THIEF) == []
    # someone who already has access does not use up an invite meant for someone else
    code = invite(OWNER).json["code"]
    assert claim(MOM, code).status_code == 200
    assert len(C.get("/auth/site/home01/invites", headers=OWNER).json["invites"]) == 1
    # a removed owner's invites die with them, and they cannot come back with the card
    uid = query("SELECT id FROM users WHERE email='owner@example.com'")[0][0]
    query("DELETE FROM grants WHERE user_id=? AND site_id='home01'", uid)
    assert claim(THIEF, code).status_code == 404 and claim(OWNER, code_of["home01"]).status_code == 409
    query("INSERT INTO grants VALUES (?,'home01','owner')", uid)
    query("DELETE FROM login_fail"); query("DELETE FROM invites")
    for _ in range(gw.MAX_INVITES):
        assert invite(OWNER).status_code == 200
    assert invite(OWNER).status_code == 409
    query("DELETE FROM invites")


def test_two_people_at_the_same_moment():
    code = invite(OWNER, "home02").json["code"]
    people = [signup("racer%d" % i) for i in range(6)]
    got, gate = [], threading.Barrier(6)

    def go(h):
        c = gw.app.test_client(); gate.wait()
        got.append(c.post("/auth/claim", json={"code": code}, headers=h).status_code)
    ts = [threading.Thread(target=go, args=(h,)) for h in people]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert got.count(200) == 1 and sum(sees(h) == ["home02"] for h in people) == 1, got
    query("DELETE FROM login_fail")


def test_guessing_codes_is_stopped():
    codes = [claim(THIEF, "ZZZZ-%04d" % i).status_code for i in range(30)]
    assert 429 in codes
    # new accounts are free, so the address is counted too
    n = 0
    for i in range(12):
        h = signup("bot%d" % i)
        for j in range(8):
            r = C.post("/auth/claim", json={"code": "YY%02d-%04d" % (i, j)}, headers=h).status_code
            n += r == 404
    assert n <= 40, n
    query("DELETE FROM login_fail")
    for odd in (None, 5, ["a"], {"a": 1}, "", "💥" * 50, "A" * 100000):
        assert claim(OWNER, odd).status_code in (404, 429)
    query("DELETE FROM login_fail")


def test_copied_settings_cannot_pass_for_the_box():
    assert report("home01").status_code == 200                                      # a box from before this still works
    assert report("home01", KEY["home01"], wifi="Real Wi-Fi", signal_dbm=-50).status_code == 200
    gw._KEY_TOLD.clear(); MAIL.clear()
    query("UPDATE users SET is_admin=1 WHERE email='other@example.com'")
    try:
        for bad in (None, "e" * 64, "short", KEY["home02"]):
            r = report("home01", bad, wifi="Thief")
            assert r.status_code == 403 and r.json["reason"] == "box_key"
        assert len([m for m in MAIL if "home01" in m[1]]) == 1 and "lost-box home01" in MAIL[-1][2]    # told once, not per try
    finally:
        query("UPDATE users SET is_admin=0 WHERE email='other@example.com'")
    assert gw._RELAY["home01"]["wifi"] == "Real Wi-Fi"
    assert report("home02", KEY["home01"], stream="sp-home01").status_code == 403    # nor for another home
    assert report("home01", KEY["home01"]).status_code == 200                        # the real box never noticed


def test_a_carried_camera_needs_the_carrying_boxs_key():
    query("INSERT OR REPLACE INTO site_prefs VALUES ('home01','box_of','home02')") if len(query("PRAGMA table_info(site_prefs)")) == 3 else \
        query("INSERT OR REPLACE INTO site_prefs (site_id, key, value) VALUES ('home01','box_of','home02')")
    assert report("home02", KEY["home02"]).status_code == 200
    assert report("home01", KEY["home02"], box="home02").status_code == 200
    assert report("home01", "e" * 64, box="home02").status_code == 403
    query("UPDATE site_prefs SET value='' WHERE key='box_of'")


def test_nonsense_from_a_box_harms_nobody_else():
    for bad in ({"temp_c": "hot"}, {"temp_c": [1]}, {"temp_c": 1e300}, {"signal_dbm": {"a": 1}}, {"wifi": "x" * 9000 + "\n\nReset your password at"},
                {"state": ["a"]}, {"code": 7}, {"camera": True}, {"box": {"a": 1}}):
        assert report("home01", KEY["home01"], **bad).status_code in (200, 403), bad
        lines = gw.fleet_lines()                                                    # every admin's daily email
        assert len(lines) == 3 and all("\n" not in l and len(l) < 400 for l in lines), lines
    for raw in ("[]", "5", "null", "{", ""):
        r = C.post("/relay/home01/status", data=raw, content_type="application/json", headers={"X-Relay-Key": "sp-home01", "X-Box-Key": KEY["home01"]})
        assert r.status_code == 200, raw
    assert C.get("/auth/site/home01/relay", headers=OWNER).status_code == 200


def test_sensors():
    def send(key, box=None, **e):
        h = {"X-Relay-Key": key, **({"X-Box-Key": box} if box else {})}
        return C.post("/relay/home01/sensor", json={"sensor_id": "bath", "room": "Bathroom", "kind": "radar", "event": "fall", "at": "2026-12-27T10:00:00", **e}, headers=h).status_code
    EVENTS.clear()
    assert send("sp-home01", KEY["home01"]) == 200 and send("sensor-home01") == 200
    assert send("sp-home01") == 403 and send("sensor-home03") == 403 and send("wrong") == 403
    assert send("sensor-home01", extra="x", room=["a"]) == 200
    assert len(EVENTS) == 3 and set(EVENTS[-1]) == {"sensor_id", "kind", "event", "at"}, EVENTS
    assert report("home01", stream="sensor-home01").status_code == 403              # a sensor's key is good for nothing else
    many = [send("sensor-home01", sensor_id="s%d" % i) for i in range(30)]
    assert many.count(200) == gw.MAX_SENSORS - 1 and send("sensor-home01") == 200    # the real one always gets through


def test_a_live_picture_ends_when_access_ends():
    gw.LIVE_RECHECK_S = 0.3

    def watch(h, change, view="both"):
        r = C.get("/s/home01/camera/stream64?view=" + view, headers=h, buffered=False)
        assert r.status_code == 200, r.status_code
        it, t0, done = iter(r.response), time.time(), False
        for _ in it:
            if not done and time.time() - t0 > 0.6:
                change(); done = time.time()
            if time.time() - t0 > 5:
                r.close(); return None                                              # still being shown
        r.close()
        return time.time() - done if done else 0
    mom = query("SELECT id FROM users WHERE email='mom@example.com'")[0][0]
    assert watch(MOM, lambda: None) is None                                         # an allowed person is never cut off
    took = watch(MOM, lambda: C.post("/auth/site/home01/members/%d/remove" % mom, headers=OWNER))
    assert took and took < 2, took
    query("INSERT OR IGNORE INTO grants VALUES (?,'home01','caregiver')", mom)
    lock = lambda v: C.post("/auth/site/home01/settings", json={"video_locked": v}, headers=OWNER)
    took = watch(MOM, lambda: lock(True))
    assert took and took < 2, took
    assert watch(MOM, lambda: None, "skeleton") is None                             # stick figures go on
    lock(False)


def test_the_box_makes_and_keeps_its_own_key():
    k = vr.box_key()
    assert len(k) == 64 and stat.S_IMODE(os.stat(vr.KEY_FILE).st_mode) == 0o600
    vr._KEY["value"] = None
    assert vr.box_key() == k                                                        # the same after a restart
    open(vr.KEY_FILE, "w").write("damaged"); vr._KEY["value"] = None
    assert vr.box_key() != k and len(vr.box_key()) == 64
    old, vr.KEY_FILE, vr._KEY["value"] = vr.KEY_FILE, "/proc/nope/box.key", None    # a card that cannot be written
    assert vr.box_key() is None
    vr.KEY_FILE = old


def test_lost_box():
    import vigilctl as v
    T = tempfile.mkdtemp()
    os.environ["VIGILCTL_NO_DOCKER"] = "1"
    v.HERE, v.CONF, v.DATA, v.STATE = T, T + "/config", T + "/data", T + "/config/state.json"
    os.makedirs(v.CONF)
    db = os.path.join(T, "gw.db")
    c = sqlite3.connect(db)
    c.executescript("CREATE TABLE site_prefs (site_id TEXT, key TEXT, value TEXT, PRIMARY KEY (site_id, key));"
                    "CREATE TABLE users (id INTEGER, email TEXT); CREATE TABLE grants (user_id INT, site_id TEXT, role TEXT);"
                    "INSERT INTO site_prefs VALUES ('home01','box_key','a'),('home02','box_key','b'),('home03','box_key','c'),"
                    "('home01','claimed_at','x'),('home02','box_of','home01'); INSERT INTO users VALUES (1,'o@example.com');"
                    "INSERT INTO grants VALUES (1,'home01','owner');")
    c.commit(); c.close()
    v.gw_db = lambda: sqlite3.connect(db)
    st = {"domain": "x.test", "reader_pass": "r", "cameras": [
        {"id": i, "name": i, "api_key": "a", "stream_user": "cam_" + i, "stream_pass": "p" + i, "ntfy_topic": "t"} for i in ("home01", "home02", "home03")]}
    v.migrate(st); v.save(st); v.render(st)
    before = {x["id"]: dict(x) for x in v.load()["cameras"]}
    ns = argparse.Namespace(camera="home01", yes=True)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        v.cmd_lost_box(ns)
    after = {x["id"]: x for x in v.load()["cameras"]}
    for k in ("stream_pass", "srt_passphrase"):
        assert after["home01"][k] != before["home01"][k] and after["home02"][k] != before["home02"][k]
        assert after["home03"][k] == before["home03"][k]                            # another home is not touched
    assert after["home01"]["setup_code"] != before["home01"]["setup_code"] and after["home01"]["api_key"] == "a"
    everything = "".join(open(os.path.join(v.CONF, f)).read() for f in os.listdir(v.CONF)) + open(T + "/docker-compose.yml").read()
    for old in (before["home01"]["stream_pass"], before["home01"]["srt_passphrase"], before["home01"]["setup_code"], before["home02"]["srt_passphrase"]):
        assert '"%s"' % old not in everything and ": %s\n" % old not in everything and "=%s\n" % old not in everything
    row = lambda: sorted(sqlite3.connect(db).execute("SELECT site_id, key, value FROM site_prefs").fetchall())
    assert row() == [("home01", "claimed_at", "x"), ("home02", "box_of", ""), ("home03", "box_key", "c")], row()
    assert "Tailscale" in out.getvalue() and "Wi-Fi" in out.getvalue() and before["home01"]["stream_pass"] not in out.getvalue()
    assert stat.S_IMODE(os.stat(v.CONF + "/relay_home01.env").st_mode) == 0o600
    # each camera's server can read its own video only
    mtx = open(v.CONF + "/mediamtx.yml").read()
    assert "user: reader\n" not in mtx
    for i in after:
        assert "  - user: reader_%s\n    pass: %s\n    ips: []\n    permissions:\n      - action: read\n        path: %s\n" % (i, after[i]["reader_pass"], i) in mtx
    assert len({x["reader_pass"] for x in after.values()}) == 3
    # a card is released only when nobody has access any more
    try:
        v.cmd_release(ns); assert False, "released a camera somebody still uses"
    except SystemExit as e:
        assert "o@example.com" in str(e)
    c = sqlite3.connect(db); c.execute("DELETE FROM grants"); c.commit(); c.close()
    with contextlib.redirect_stdout(io.StringIO()):
        v.cmd_release(ns); v.cmd_reset_box(argparse.Namespace(camera="home03"))
    assert row() == [("home02", "box_of", "")]


def test_ssh_lock_never_locks_the_owner_out():
    T = tempfile.mkdtemp()
    conf, keys = T + "/d/01-vigil.conf", T + "/keys"
    run = lambda *a: subprocess.run(["bash", os.path.join(HERE, "..", "relay", "lock_ssh.sh"), *a], capture_output=True, text=True,
                                    env={**os.environ, "VIGIL_SSHD_CONF": conf, "VIGIL_KEYS": keys})
    r = run()
    assert r.returncode == 1 and "lock you out" in r.stdout and not os.path.exists(conf), r
    open(keys, "w").write("# nothing yet\n")
    assert run().returncode == 1
    open(keys, "a").write("ssh-ed25519 AAAA mac\n")
    r = run()
    assert r.returncode == 0 and "PasswordAuthentication no" in open(conf).read(), r
    assert run("--undo").returncode == 0 and not os.path.exists(conf)


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
