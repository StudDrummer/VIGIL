"""HOMES_V1: cameras in one home are one home. People added on any camera in a home appear on
every camera in it, a rename follows, a deliberate removal is not undone, alerts from every room
come back as one list that says which room, and two families who both call a place "Home" are
never joined. The camera servers are faked in memory; nothing leaves this machine."""
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
os.makedirs(os.path.join(TMP, "config"))
SITES = [{"id": s, "name": s, "api_key": "k-" + s, "internal_url": "http://%s.local" % s}
         for s in ("home01", "home02", "home03", "other01")]
json.dump({"sites": SITES}, open(os.path.join(TMP, "config", "sites.json"), "w"))
os.environ.update(VIGIL_CONFIG=os.path.join(TMP, "config"), VIGIL_DATA=os.path.join(TMP, "data"), VIGIL_WATCHDOG="0")
sys.path.insert(0, os.path.join(HERE, "..", "cloud", "gateway"))
import gateway  # noqa: E402

C = gateway.app.test_client()
fails = 0


def check(name, ok, extra=""):
    global fails
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else "   " + str(extra)))
    fails += 0 if ok else 1


# ---- fake camera servers
PEOPLE = {s["id"]: [] for s in SITES}
ALERTS = {s["id"]: [] for s in SITES}
DOWN = set()
_n = [0]


class R:
    def __init__(self, code, data):
        self.status_code, self._d, self.ok = code, data, code < 400

    def json(self):
        return self._d


def _site(url):
    host = url.split("//")[1].split(".local")[0]
    if host in DOWN:
        raise gateway.requests.ConnectionError("down")
    return host, url.split(".local")[1]


def fake_get(url, headers=None, timeout=None, **kw):
    sid, path = _site(url)
    assert headers.get("X-VIGIL-Key") == "k-" + sid
    if path == "/persons":
        return R(200, [dict(p) for p in PEOPLE[sid]])
    if path == "/alerts/all":
        return R(200, [dict(a) for a in ALERTS[sid]])
    return R(404, {})


def fake_post(url, json=None, headers=None, timeout=None, **kw):
    sid, path = _site(url)
    assert headers.get("X-VIGIL-Key") == "k-" + sid
    if path == "/persons/new":
        if any((p["name"] or "").lower() == json["name"].lower() for p in PEOPLE[sid]):
            return R(409, {"status": "error", "reason": "already there"})
        _n[0] += 1
        pid = "named_%d" % _n[0]
        PEOPLE[sid].append({"id": pid, "name": json["name"], "is_resident": json.get("is_resident", 0),
                            "photo_b64": json.get("photo_b64"),
                            # like Server.py /persons/new: both are "now", though nobody was seen
                            "first_seen_at": "2026-12-21T23:00:00", "last_seen_at": "2026-12-21T23:00:00"})
        return R(200, {"status": "ok", "person_id": pid})
    if path.endswith("/identify"):
        pid = path.split("/")[2]
        for p in PEOPLE[sid]:
            if p["id"] == pid:
                p["name"], p["is_resident"] = json["name"], 1 if json.get("is_resident") else 0
                return R(200, {"status": "ok"})
        return R(404, {})
    return R(404, {})


gateway.requests.get, gateway.requests.post = fake_get, fake_post


def person(sid, name, resident=0, seen=None, photo="ph"):
    _n[0] += 1
    PEOPLE[sid].append({"id": "p%d" % _n[0], "name": name, "is_resident": resident, "photo_b64": photo,
                        "last_seen_at": seen})


def names(sid):
    return sorted(p["name"] for p in PEOPLE[sid] if p["name"])


def user(email, grants):
    c = gateway.sqlite3.connect(gateway.DB_PATH)
    uid = c.execute("INSERT INTO users (email, name, pw_hash) VALUES (?,?,?)", (email, email, "x")).lastrowid
    c.execute("INSERT INTO tokens VALUES (?,?,?,?,?)", (gateway._h("t-" + email), uid, time.time(), time.time() + 9e6, ""))
    for sid, role in grants:
        c.execute("INSERT INTO grants VALUES (?,?,?)", (uid, sid, role))
    c.commit(); c.close()
    return {"X-VIGIL-Key": "t-" + email}


me = user("rushil@x.test", [("home01", "owner"), ("home02", "owner"), ("home03", "owner")])
mom = user("mom@x.test", [("home01", "caregiver"), ("home02", "caregiver")])
stranger = user("s@x.test", [("other01", "owner")])

# ---- naming a home and its rooms
r = C.post("/auth/site/home01/settings", json={"name": "Living room", "home": "Lals Home"}, headers=me)
check("room and home are saved", r.status_code == 200 and r.get_json()["site"]["home"] == "Lals Home", r.get_json())
C.post("/auth/site/home02/settings", json={"name": "Kitchen", "home": "lals home "}, headers=me)
C.post("/auth/site/home03/settings", json={"name": "Grandpa's room", "home": "India"}, headers=me)
C.post("/auth/site/other01/settings", json={"name": "Den", "home": "Lals Home"}, headers=stranger)
g = gateway._home_groups()
check("same home name (any case or spaces) groups the cameras", g["home01"] == ["home01", "home02"], g)
check("another of my homes stays apart", g["home03"] == ["home03"], g)
check("a stranger's home with the same name is never joined", g["other01"] == ["other01"], g)

# ---- people are shared across the home
person("home01", "Rushil", 1, "2026-12-21T10:00:00")
person("home01", "Shivani", 0, "2026-12-21T09:00:00")
person("home02", "Rushil", 1, "2026-12-21T11:00:00")
person("home02", None)                                    # an unnamed visitor stays where seen
r = C.post("/auth/home/home01/sync", headers=me).get_json()
check("sync copies Shivani to the kitchen", names("home02") == ["Rushil", "Shivani"], r)
check("nothing is duplicated", names("home01") == ["Rushil", "Shivani"], names("home01"))
check("the copied person keeps her photo", [p for p in PEOPLE["home02"] if p["name"] == "Shivani"][0]["photo_b64"] == "ph")
check("the stranger's camera is untouched", names("other01") == [])
check("my other home is untouched", names("home03") == [])

person("home02", "Nani", 0)
gateway.sync_all_homes()
check("the background pass shares a person added later", "Nani" in names("home01"), names("home01"))

# a rename on one camera follows to the others, without a duplicate
kit = [p for p in PEOPLE["home02"] if p["name"] == "Shivani"][0]
kit["name"] = "Mom"
gateway.sync_all_homes()
check("a rename follows to every room", names("home01") == ["Mom", "Nani", "Rushil"], names("home01"))
check("and leaves no copy under the old name", names("home02") == ["Mom", "Nani", "Rushil"], names("home02"))

# removing someone from one room on purpose is not undone
PEOPLE["home01"] = [p for p in PEOPLE["home01"] if p["name"] != "Nani"]
gateway.sync_all_homes()
check("a removal is respected", "Nani" not in names("home01"), names("home01"))

# a room whose camera does not answer is skipped, the rest still sync
DOWN.add("home02")
person("home01", "Dad", 0)
r = C.post("/auth/home/home01/sync", headers=me)
check("a silent camera does not fail the sync", r.status_code == 200 and r.get_json()["skipped"] == ["Kitchen"], r.get_json())
DOWN.discard("home02")
gateway.sync_all_homes()
check("it catches up when back", "Dad" in names("home02"), names("home02"))

check("a caregiver cannot start a sync", C.post("/auth/home/home01/sync", headers=mom).status_code == 403)

# ---- one list of people for the home
r = C.get("/auth/home/home02/people", headers=mom).get_json()
pp = {p["name"]: p for p in r["people"]}
check("people are listed once per home", sorted(pp) == ["Dad", "Mom", "Nani", "Rushil"], sorted(pp))
check("last seen is the latest room", pp["Rushil"]["last_room"] == "Kitchen" and pp["Rushil"]["last_seen_at"] == "2026-12-21T11:00:00", pp["Rushil"])
check("each room's record is listed", sorted(x["room"] for x in pp["Rushil"]["rooms"]) == ["Kitchen", "Living room"], pp["Rushil"])
check("someone only copied to a room was not seen there", pp["Dad"]["last_room"] is None, pp["Dad"])
check("visitors are counted per room", r["visitors"] == [{"site_id": "home02", "room": "Kitchen", "count": 1}], r["visitors"])

# ---- one alert list for the home, saying which room
ALERTS["home01"] = [{"id": 7, "alert_type": "fall", "detected_at": "2026-12-21T08:00:00", "seen": 0}]
ALERTS["home02"] = [{"id": 7, "alert_type": "stillness", "detected_at": "2026-12-21T09:30:00", "seen": 0}]
ALERTS["home03"] = [{"id": 1, "alert_type": "fall", "detected_at": "2026-12-21T09:45:00", "seen": 0}]
r = C.get("/auth/home/home01/alerts", headers=mom).get_json()
a = r["alerts"]
check("alerts from both rooms, newest first", [x["room"] for x in a] == ["Kitchen", "Living room"], a)
check("each alert says its home", r["home"] == "Lals Home" and all(x["site_id"] in ("home01", "home02") for x in a), r)
check("same alert number in two rooms stays two alerts", len({x["key"] for x in a}) == 2, a)
check("the other home's fall is not in this list", all(x["site_id"] != "home03" for x in a))
DOWN.add("home01")
r = C.get("/auth/home/home02/alerts", headers=mom).get_json()
check("a silent room is reported, not hidden", [x["ok"] for x in r["rooms"] if x["id"] == "home01"] == [False], r["rooms"])
DOWN.discard("home01")
check("someone without the camera cannot read its home", C.get("/auth/home/home01/alerts", headers=stranger).status_code == 403)

# a caregiver granted only one camera of the home sees only that camera's alerts
care1 = user("aunt@x.test", [("home02", "caregiver")])
r = C.get("/auth/home/home02/alerts", headers=care1).get_json()
check("only cameras you were given", {x["site_id"] for x in r["alerts"]} == {"home02"}, r)

# ---- renaming the home renames it on every camera in it
r = C.post("/auth/home/home02/rename", json={"to": "Lal Family Home"}, headers=me).get_json()
hs = {s["id"]: s["home"] for s in r["sites"]}
check("home rename reaches every room", hs["home01"] == hs["home02"] == "Lal Family Home" and hs["home03"] == "India", hs)
check("blank home name is refused", C.post("/auth/home/home02/rename", json={"to": " "}, headers=me).status_code == 400)

# ---- a fall push says the room and the home
sent = []
gateway.send_apns = lambda uids, title, body, **kw: sent.append((title, body)) or 1
C.post("/internal/push/home01", json={"title": "VIGIL: possible fall", "message": "Please check now."},
       headers={"X-VIGIL-Key": "k-home01"})
check("the push names the room and home", sent and "Living room" in sent[0][1] and "Lal Family Home" in sent[0][1], sent)

# merging two entries of one person, and a camera that was reset, are not removals
person("home03", "Asha"); person("home03", "Asha"); person("home03", "Ravi")
C.post("/auth/site/home03/settings", json={"home": "Lal Family Home"}, headers=me)
gateway.sync_all_homes()
PEOPLE["home03"].pop(0)
gateway.sync_all_homes()
PEOPLE["home03"][:] = []
gateway.sync_all_homes()
check("a reset camera gets everyone back", {"Asha", "Ravi"} <= set(names("home03")), names("home03"))
# two syncs at once
import threading  # noqa: E402
person("home01", "Priya")
ts = [threading.Thread(target=gateway.sync_all_homes) for _ in range(4)]
[t.start() for t in ts]; [t.join() for t in ts]
con = gateway.sqlite3.connect(gateway.DB_PATH)
check("syncs at the same moment add once and mark nobody removed",
      names("home02").count("Priya") == 1 and names("home03").count("Priya") == 1 and
      not con.execute("SELECT 1 FROM home_gone g JOIN home_links l ON l.key=g.key AND l.site_id=g.site_id").fetchall())

print("%d failed" % fails)
sys.exit(1 if fails else 0)
