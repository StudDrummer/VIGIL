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
