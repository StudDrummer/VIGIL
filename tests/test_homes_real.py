"""HOMES_V1 against two REAL camera servers (jetson-backend/Server.py) over HTTP, each with its own database:
people copied with photo and consent, "last seen" only from the camera itself, a rename, one alert list,
answering an alert on the camera that raised it, clear and undo, and a room that is switched off."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
BACK = os.path.join(HERE, "..", "jetson-backend")
TMP = tempfile.mkdtemp()
RUN = ("import sys;sys.path.insert(0,%r);import Server;Server.init_db();"
       "Server.app.run(host='127.0.0.1',port=int(sys.argv[1]),threaded=True)" % BACK)
fails = 0


def check(name, ok, extra=""):
    global fails
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else "   " + str(extra)))
    fails += 0 if ok else 1


sites, procs = [], {}
for sid in ("home01", "home02"):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    home = os.path.join(TMP, sid)
    os.makedirs(os.path.join(home, "passive-health-moniter"))
    env = dict(os.environ, HOME=home, VIGIL_API_KEY="k-" + sid, VIGIL_REID_NOLOAD="1")
    procs[sid] = subprocess.Popen([sys.executable, "-c", RUN, str(port)], env=env, stdout=subprocess.DEVNULL,
                                  stderr=open(os.path.join(TMP, sid + ".log"), "w"))
    sites.append({"id": sid, "name": sid, "api_key": "k-" + sid, "internal_url": "http://127.0.0.1:%d" % port})
URL = {s["id"]: s["internal_url"] for s in sites}
os.makedirs(os.path.join(TMP, "config"))
json.dump({"sites": sites}, open(os.path.join(TMP, "config", "sites.json"), "w"))
os.environ.update(VIGIL_CONFIG=os.path.join(TMP, "config"), VIGIL_DATA=os.path.join(TMP, "data"), VIGIL_WATCHDOG="0")
sys.path.insert(0, os.path.join(HERE, "..", "cloud", "gateway"))
import gateway  # noqa: E402

C = gateway.app.test_client()


def cam(sid, method, path, body=None):
    return requests.request(method, URL[sid] + path, json=body, headers={"X-VIGIL-Key": "k-" + sid}, timeout=10)


try:
    for sid in URL:
        for _ in range(120):
            try:
                if cam(sid, "GET", "/persons").ok:
                    break
            except requests.ConnectionError:
                time.sleep(0.25)
        else:
            sys.exit("server %s did not start: %s" % (sid, open(os.path.join(TMP, sid + ".log")).read()[-800:]))
    c = gateway.sqlite3.connect(gateway.DB_PATH)
    uid = c.execute("INSERT INTO users (email, name, pw_hash) VALUES ('o','o','x')").lastrowid
    c.execute("INSERT INTO tokens VALUES (?,?,?,?,?)", (gateway._h("t"), uid, time.time(), time.time() + 9e6, ""))
    for sid in URL:
        c.execute("INSERT INTO grants VALUES (?,?,'owner')", (uid, sid))
    c.commit(); c.close()
    H = {"X-VIGIL-Key": "t"}
    C.post("/auth/site/home01/settings", json={"name": "Living room", "home": "Lals Home"}, headers=H)
    C.post("/auth/site/home02/settings", json={"name": "Kitchen", "home": "Lals Home"}, headers=H)

    pid = cam("home01", "POST", "/persons/new", {"name": "Shivani", "is_resident": True, "height_cm": 160,
                                                 "photo_b64": "aGVsbG8="}).json()["person_id"]
    cam("home01", "POST", "/persons/%s/consent" % pid, {"by": "Rushil"})
    r = C.post("/auth/home/home01/sync", headers=H)
    k = {p["name"]: p for p in cam("home02", "GET", "/persons").json()}
    check("Shivani reaches the second real server", r.status_code == 200 and "Shivani" in k, (r.get_json(), list(k)))
    s_ = k.get("Shivani", {})
    check("with photo, height, consent and resident mark", s_.get("photo_b64") == "aGVsbG8=" and s_.get("height_cm") == 160
          and s_.get("consent_at") and s_.get("is_resident") == 1, {x: s_.get(x) for x in ("photo_b64", "height_cm", "consent_at")})
    p = C.get("/auth/home/home01/people", headers=H).get_json()["people"][0]
    check("nobody is shown in a room before a camera saw them", p["last_room"] is None and len(p["rooms"]) == 2, p)
    time.sleep(0.05)
    d = cam("home02", "POST", "/persons/detect", {"room_id": "room_1",
                                                  "persons": [{"person_id": s_["id"], "confidence": 0.9}]})
    p = C.get("/auth/home/home01/people", headers=H).get_json()["people"][0]
    check("once the kitchen camera sees her, she is in the kitchen", p["last_room"] == "Kitchen", (d.status_code, d.text[:200], p))
    cam("home02", "POST", "/persons/%s/identify" % s_["id"], {"name": "Mom", "is_resident": True})
    C.post("/auth/home/home01/sync", headers=H)
    check("a rename follows on the real servers",
          [x["name"] for sid in URL for x in cam(sid, "GET", "/persons").json()] == ["Mom", "Mom"])

    # ---- HOME_SYNC_V2: someone already on both cameras becomes one record
    import base64
    import numpy as np

    def both(name, field):
        return [next(p for p in cam(sid, "GET", "/persons").json() if p["name"] == name)[field] for sid in URL]

    def sync():
        assert C.post("/auth/home/home01/sync", headers=H).status_code == 200
    ids = {}
    for sid, photo, extra in (("home01", "c21hbGw=", {"height_cm": 172}), ("home02", "YSBiaWdnZXIgY2xlYXJlciBwaG90bw==", {"birth_year": 1980})):
        ids[sid] = cam(sid, "POST", "/persons/new", dict(extra, name="Rushil", photo_b64=photo)).json()["person_id"]
    cam("home01", "POST", "/persons/%s/consent" % ids["home01"], {"by": "Mom", "at": "2026-12-01 09:00:00"})
    check("two cameras start with two different photos", len(set(both("Rushil", "photo_b64"))) == 2)
    sync()
    check("one photo in every room, the clearer one", both("Rushil", "photo_b64") == ["YSBiaWdnZXIgY2xlYXJlciBwaG90bw=="] * 2, both("Rushil", "photo_b64"))
    check("details from each camera fill the other", both("Rushil", "height_cm") == [172, 172] and both("Rushil", "birth_year") == [1980, 1980])
    check("consent keeps its real date", both("Rushil", "consent_at") == ["2026-12-01 09:00:00"] * 2, both("Rushil", "consent_at"))
    cam("home01", "POST", "/persons/%s/photo/set" % ids["home01"], {"photo_b64": "bmV3"})
    sync()
    check("a new photo chosen in one room wins, though it is smaller", both("Rushil", "photo_b64") == ["bmV3"] * 2, both("Rushil", "photo_b64"))
    cam("home02", "POST", "/persons/%s/photo/set" % ids["home02"], {"photo_b64": "bmV3ZXI="})
    cam("home01", "POST", "/persons/%s/height" % ids["home01"], {"height_cm": 175})
    sync(); sync()
    check("changes made in different rooms both arrive and stay", both("Rushil", "photo_b64") == ["bmV3ZXI="] * 2 and both("Rushil", "height_cm") == [175, 175])
    cam("home02", "POST", "/persons/%s/photo/clear" % ids["home02"])
    cam("home02", "POST", "/persons/%s/away" % ids["home02"], {"away": True})
    cam("home02", "POST", "/persons/%s/consent" % ids["home02"], {"given": False})
    sync()
    check("initials, away and withdrawn consent follow", [not x for x in both("Rushil", "photo_b64")] == [True] * 2
          and both("Rushil", "away") == [1, 1] and both("Rushil", "consent_at") == [None, None])
    cam("home01", "POST", "/persons/%s/away" % ids["home01"], {"away": False})
    sync()
    check("back home follows too", both("Rushil", "away") == [0, 0])

    cam("home01", "POST", "/persons/%s/details" % ids["home01"], {"birth_year": None, "emergency_phone": "+1 206 555 0100"})
    sync()
    check("a detail can be cleared, everywhere", both("Rushil", "birth_year") == [None, None] and both("Rushil", "emergency_phone") == ["+1 206 555 0100"] * 2,
          both("Rushil", "birth_year"))
    cam("home02", "POST", "/persons/%s/height" % ids["home02"], {"height_cm": None})
    sync()
    check("and a height", both("Rushil", "height_cm") == [None, None])

    # confirmed face views, by way of the real files and tables
    rng = np.random.RandomState(1)
    f = rng.randn(5, 128).astype("float32"); f /= np.linalg.norm(f, axis=1, keepdims=True)
    face_file = os.path.join(BACK, "identity_v8_faces.npz")
    had = os.path.exists(face_file)
    if not had:
        np.savez(face_file, **{ids["home01"]: f, "someone_unnamed": f})
        try:
            got = cam("home01", "GET", "/identity/faces").json()["people"]
            check("only named people's faces are offered", list(got) == [ids["home01"]], list(got))
            sync()
            db2 = os.path.join(TMP, "home02", "passive-health-moniter", "vigil.db")
            rows = gateway.sqlite3.connect(db2).execute("SELECT person_id, b64 FROM person_faces_in").fetchall()
            check("they wait for the other camera's pipeline, under its own record of him", len(rows) == 1 and rows[0][0] == ids["home02"]
                  and np.allclose(np.frombuffer(base64.b64decode(rows[0][1]), "<f4").reshape(-1, 128), f), len(rows))
            sync()
            n = gateway.sqlite3.connect(db2).execute("SELECT COUNT(*) FROM person_faces_in").fetchone()[0]
            check("the same faces are not sent again", n == 1, n)
        finally:
            os.remove(face_file)
    check("a wrong face model is refused", cam("home02", "POST", "/persons/%s/faces" % ids["home02"], {"model": "x", "dim": 128, "b64": ""}).status_code == 409)
    check("junk is refused", cam("home02", "POST", "/persons/%s/faces" % ids["home02"], {"model": "sface_2021dec", "dim": 128, "b64": "AAAA"}).status_code == 400)

    # one day over every room
    for sid, a_, s_2 in (("home01", 600, 1200), ("home02", 300, 300)):
        cam(sid, "POST", "/persons/activity", {"items": [{"person_id": ids[sid], "active_s": a_, "still_s": s_2}]})
    d = C.get("/auth/home/home01/today?name=rushil", headers=H).get_json()
    check("minutes add up over the rooms", d["active_minutes"] == 15 and d["still_minutes"] == 25 and d["activity_level_pct"] == 37.5 and len(d["rooms"]) == 2, d)
    check("a stranger's name is not found", C.get("/auth/home/home01/today?name=nobody", headers=H).status_code == 404)
    kept = gateway.sqlite3.connect(gateway.DB_PATH).execute("SELECT * FROM home_value").fetchall()
    check("the gateway keeps fingerprints, never a photo or a detail", kept and all(len(x[2]) == 24 for x in kept))

    r = cam("home02", "POST", "/alert/fall", {"hip_drop_pct": 0.5, "torso_angle": 80})
    a = C.get("/auth/home/home01/alerts", headers=H).get_json()["alerts"]
    check("a kitchen fall shows while viewing the living room", len(a) == 1 and a[0]["room"] == "Kitchen"
          and a[0]["alert_type"] == "fall" and not a[0]["seen"], (r.text, a))
    r = C.post("/s/%s/alerts/%s/ack" % (a[0]["site_id"], a[0]["id"]), json={"acknowledged_by": "Rushil"}, headers=H)
    a = C.get("/auth/home/home01/alerts", headers=H).get_json()["alerts"]
    check("it is answered on the kitchen camera", r.status_code == 200 and a[0]["seen"], (r.status_code, a))
    b = C.post("/s/home02/alerts/clear", json={}, headers=H).get_json().get("batch")
    n0 = len(C.get("/auth/home/home01/alerts", headers=H).get_json()["alerts"])
    C.post("/s/home02/alerts/unclear", json={"batch": b}, headers=H)
    n1 = len(C.get("/auth/home/home01/alerts", headers=H).get_json()["alerts"])
    check("clear and undo work through the gateway", (n0, n1) == (0, 1), (n0, n1))

    procs["home01"].terminate(); procs["home01"].wait()
    d = C.get("/auth/home/home01/alerts", headers=H).get_json()
    check("one camera off: the other's fall still shows, and the silent room is named",
          len(d["alerts"]) == 1 and [x["name"] for x in d["rooms"] if not x["ok"]] == ["Living room"], d)
finally:
    for p_ in procs.values():
        p_.kill()
print("%d failed" % fails)
sys.exit(1 if fails else 0)
