"""CONSENT_V1: who agreed to a camera is recorded by its owner, shown to everyone on the camera,
and never blocks monitoring."""
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
os.makedirs(os.path.join(TMP, "config"))
json.dump({"sites": [{"id": "home01", "name": "Bedroom", "api_key": "k", "internal_url": "http://127.0.0.1:1"}]},
          open(os.path.join(TMP, "config", "sites.json"), "w"))
os.environ.update(VIGIL_CONFIG=os.path.join(TMP, "config"), VIGIL_DATA=os.path.join(TMP, "data"), VIGIL_WATCHDOG="0")
sys.path.insert(0, os.path.join(HERE, "..", "cloud", "gateway"))
import gateway  # noqa: E402

C = gateway.app.test_client()
fails = 0


def check(name, ok, extra=""):
    global fails
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else "   " + str(extra)))
    fails += 0 if ok else 1


def user(email, role):
    c = gateway.sqlite3.connect(gateway.DB_PATH)
    uid = c.execute("INSERT INTO users (email, name, pw_hash) VALUES (?,?,?)", (email, email, "x")).lastrowid
    c.execute("INSERT INTO tokens VALUES (?,?,?,?,?)", (gateway._h("t-" + email), uid, time.time(), time.time() + 9e6, ""))
    c.execute("INSERT INTO grants VALUES (?,?,?)", (uid, "home01", role))
    c.commit(); c.close()
    return {"X-VIGIL-Key": "t-" + email}


own, care = user("o@x.test", "owner"), user("c@x.test", "caregiver")
site = lambda h: [x for x in C.post("/auth/site/home01/settings", json={}, headers=own).get_json()["sites"]][0]
check("starts unrecorded", site(own)["consent_at"] is None)
r = C.post("/auth/site/home01/settings", json={"consent": {"who": "Grandpa himself", "notice": True}}, headers=care)
check("a caregiver cannot record it", r.status_code == 403)
r = C.post("/auth/site/home01/settings", json={"consent": {"who": "  "}}, headers=own)
check("who agreed is required", r.status_code == 400)
r = C.post("/auth/site/home01/settings", json={"consent": {"who": "Grandpa himself", "notice": True}}, headers=own).get_json()
s = r["site"]
check("owner records it", s["consent_who"] == "Grandpa himself" and s["consent_notice"] is True and s["consent_at"], s)
check("the name stays", s["name"] == "Bedroom", s)
r = C.post("/auth/site/home01/settings", json={"consent": {"clear": True}}, headers=own).get_json()
check("can be cleared", r["site"]["consent_at"] is None and r["site"]["consent_who"] == "", r["site"])
print("%d failed" % fails)
sys.exit(1 if fails else 0)
